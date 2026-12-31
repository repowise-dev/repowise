"""Contracts inside one repository: ``.repowise/contracts.json``.

The workspace run (:func:`.contracts.run_contract_extraction`) matches callers
in one repo to routes in another. A monorepo holds both sides in one checkout,
split into services by its build units, and the
matcher already links across services within a repo. This runs the same
extractors, the same matching and the same store format over that one repo,
at the end of ``init`` and ``update``, where
:func:`.config.in_repo_contracts_on` says the repo keeps its own.

Data and package-surface contracts stay off: a table two packages of one
program share is not an API contract, and a package surface needs another repo
to publish it.

Incremental by HEAD and the dirty tree. The store's ``repo_provenance`` row
names the HEAD it was read at, the extraction settings, and a fingerprint of
the uncommitted files that can hold a contract. A run re-extracts only when a
commit since that HEAD, or an uncommitted edit, touches such a file; otherwise
the stored rows stand (and a moved HEAD is re-stamped). Anything it cannot
answer (no git, an unreadable diff) resolves toward re-extraction.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from repowise.core.workspace.config import ContractConfig
from repowise.core.workspace.contracts import (
    CONTRACTS_FILENAME,
    CONTRACTS_VERSION,
    INDEXED_KEY,
    SERVICES_FP_KEY,
    ContractStore,
    normalize_contract_id,
    write_contract_store,
)

if TYPE_CHECKING:
    from repowise.core.build_units.services import RepoServices
    from repowise.core.workspace.breaking_change import BreakingChange
    from repowise.core.workspace.repo_index import StoredSymbols

_log = logging.getLogger("repowise.workspace.repo_contracts")

#: ``repo_provenance`` key holding the uncommitted-files fingerprint.
DIRTY_FP_KEY = "dirty_fp"


@dataclass(frozen=True)
class WalkedTree:
    """The files an index run already walked, to extract from in place of a second walk."""

    #: Repo-relative path to bytes; None for a file to read from disk.
    files: Mapping[str, bytes | None]
    #: ``TraversalStats.listed`` of that walk.
    listed: int | None


def repo_contracts_path(repo_path: Path) -> Path:
    return repo_path / ".repowise" / CONTRACTS_FILENAME


def repo_contract_config() -> ContractConfig:
    """HTTP, gRPC, socket and topic only (see the module docstring)."""
    return ContractConfig(detect_data=False, detect_code_api=False)


@dataclass(frozen=True)
class RepoContractsResult:
    """What one run did: ``extracted`` false means the stored rows were kept."""

    extracted: bool
    contracts: int
    #: Links inside the repo: calls to routes (``contract_links``), and a gateway to the
    #: services it forwards to.
    links: int
    path: Path
    #: The rows a re-extraction replaced, when they were read the same way (same
    #: settings, same index state); None on a first run, a reuse, or rows that
    #: cannot be compared, so a diff only ever reflects a change in the code.
    previous: ContractStore | None = None
    #: The rows a re-extraction wrote; None when the stored rows were kept.
    current: ContractStore | None = None
    #: Edges to another repo known only by its host (the rest of ``service_links``).
    service_links: int = 0


def _link_counts(store: ContractStore) -> tuple[int, int]:
    """``(inside the repo, to other repos)`` of the links *store* holds."""
    inside = sum(lk.provider_repo == lk.consumer_repo for lk in store.service_links)
    return len(store.contract_links) + inside, len(store.service_links) - inside


def drop_repo_contracts(repo_path: Path) -> None:
    """Remove what :func:`run_repo_contract_extraction` stored, for a repo that keeps none now."""
    from .extractors.http.file_reads import CALL_READS_FILENAME, ROUTE_READS_FILENAME
    from .network_probe import PROBE_HITS_FILENAME
    from .run_view import RUN_VIEW_FILENAME

    stored = repo_contracts_path(repo_path)
    for name in (RUN_VIEW_FILENAME, ROUTE_READS_FILENAME, CALL_READS_FILENAME, PROBE_HITS_FILENAME):
        stored.with_name(name).unlink(missing_ok=True)
    stored.unlink(missing_ok=True)


async def run_repo_contract_extraction(
    repo_path: Path,
    walked: WalkedTree | None = None,
    symbols: StoredSymbols | None = None,
) -> RepoContractsResult:
    """Extract and match *repo_path*'s contracts into ``.repowise/contracts.json``.

    Raises on failure; the file is written atomically, so a failed run leaves
    the previous one in place. Does not read ``contracts.in_repo``: the
    caller gates on it before importing this module. *walked* is used only
    while the repo still holds what it says, and *symbols*, the stored ones this
    process already read, while the store does.
    """
    from .contracts import _extraction_config_fingerprint
    from .extractors.masstransit import MessageTypeIndex
    from .repo_index import load_services_by_repo, services_or_last
    from .run_view import write_run_view
    from .update import get_head_commit

    repo_path = repo_path.resolve()
    alias = repo_path.name
    out_path = repo_contracts_path(repo_path)
    contract_config = repo_contract_config()
    wanted = _Relevance(contract_config)
    excludes = _repo_exclude_patterns(repo_path)
    # The repo's own exclude_patterns decide the walk too, so they key reuse.
    config_fp = hashlib.sha256(
        json.dumps(
            [
                _extraction_config_fingerprint(
                    contract_config, set(), MessageTypeIndex(), {alias: repo_path}
                ),
                excludes,
            ]
        ).encode()
    ).hexdigest()[:16]

    head, dirty_fp, services_by_repo = await asyncio.gather(
        asyncio.to_thread(get_head_commit, repo_path),
        asyncio.to_thread(_dirty_fingerprint, repo_path, wanted),
        load_services_by_repo({alias: repo_path}),
    )
    prior = _read_quietly(out_path)
    services_fp = services_by_repo[alias].fingerprint() if alias in services_by_repo else None
    services = services_or_last(services_by_repo, [alias], prior.contracts if prior else ())[alias]
    stamped = (prior.repo_provenance.get(alias) if prior is not None else None) or {}
    if (
        prior is not None
        and services_fp in (None, stamped.get(SERVICES_FP_KEY))
        and _names_hold(prior.service_names, services_by_repo.get(alias))
        and _stamp_holds(stamped, prior, head, dirty_fp, config_fp, repo_path)
    ):
        assert head is not None
        inside, outside = _link_counts(prior)
        # The rows stand, and what the build files say of the code they ship may not.
        await write_run_view(prior, {alias: services}, {alias: repo_path}, out_path.parent)
        if stamped["head"] == head:
            return RepoContractsResult(
                False,
                len(prior.contracts),
                inside,
                out_path,
                service_links=outside,
            )
        if await asyncio.to_thread(
            _commits_leave_contracts_alone, repo_path, stamped["head"], head, wanted
        ):
            # Same rows, read at an older commit no contract file has moved
            # since: re-stamp so the next diff starts here.
            prior.repo_provenance[alias] = {**stamped, "head": head}
            write_contract_store(prior, out_path)
            return RepoContractsResult(
                False,
                len(prior.contracts),
                inside,
                out_path,
                service_links=outside,
            )

    # Asked after the fingerprint: an edit from here on differs from it, so the next run
    # extracts again; one from before it is an edit the walk may have missed.
    held = (
        walked.files
        if walked is not None and await asyncio.to_thread(_tree_stands, repo_path, excludes, walked)
        else None
    )
    store, indexed = await _extract(
        repo_path,
        alias,
        contract_config,
        head,
        excludes,
        services,
        held,
        symbols,
    )
    store.repo_provenance = {
        alias: {
            "head": head or "",
            "extracted_at": store.generated_at,
            "config_fp": config_fp,
            DIRTY_FP_KEY: dirty_fp or "",
            SERVICES_FP_KEY: services_fp or "",
            INDEXED_KEY: "1" if indexed else "",
        }
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    write_contract_store(store, out_path)
    await write_run_view(store, {alias: services}, {alias: repo_path}, out_path.parent)
    comparable = (
        prior is not None
        and prior.version == CONTRACTS_VERSION
        and stamped.get("config_fp") == config_fp
        and (stamped.get(INDEXED_KEY) == "1") == indexed
    )
    inside, outside = _link_counts(store)
    return RepoContractsResult(
        True,
        len(store.contracts),
        inside,
        out_path,
        previous=prior if comparable else None,
        current=store,
        service_links=outside,
    )


@dataclass(frozen=True)
class RepoContractChange:
    """How a re-extraction moved the repo's contracts.

    ``changed`` counts contract ends added, removed or changed in shape, on
    either side. ``breaking`` holds one breaking change per contract with a
    consumer in another service, the ones a caller in this repo will feel.
    """

    changed: int
    breaking: list[BreakingChange]


def diff_repo_contracts(previous: ContractStore, current: ContractStore) -> RepoContractChange:
    """The workspace breaking-change diff, filtered by (repo, service).

    A workspace gates on a consumer in another repo; inside one repo the
    boundary that matters is the service, so a break counts only when a caller
    outside the provider's own service is linked to it.
    """
    from .breaking_change import (
        SEVERITY_BREAKING,
        consumers_outside_service,
        detect_breaking_changes,
    )

    def ends(store: ContractStore) -> set[tuple[str, str | None, str]]:
        return {(c.role, c.service, normalize_contract_id(c.contract_id)) for c in store.contracts}

    changes = detect_breaking_changes(previous, current).changes
    changed = (ends(previous) ^ ends(current)) | {
        ("provider", c.provider_service, normalize_contract_id(c.contract_id)) for c in changes
    }
    # One entry per broken contract, counted in the same unit as ``changed``:
    # a route that lost three fields is one break, named once.
    breaking: dict[tuple[str, str | None, str], BreakingChange] = {}
    for c in changes:
        if c.severity == SEVERITY_BREAKING and consumers_outside_service(c):
            key = (c.provider_repo, c.provider_service, normalize_contract_id(c.contract_id))
            breaking.setdefault(key, c)
    return RepoContractChange(changed=len(changed), breaking=list(breaking.values()))


def _names_stamp(services: RepoServices | None) -> str:
    """What the stored service names depend on besides HEAD: how this version reads them, and
    what each service is called, which is how a gateway and its target are found."""
    from .service_names import service_names_fingerprint, services_fingerprint

    called = services_fingerprint(services) if services is not None else ""
    return f"{service_names_fingerprint({}, None)}:{called}"


def _names_hold(stored: dict[str, Any], services: RepoServices | None) -> bool:
    """Whether *stored* names are what this version would read. What the services are called
    counts only in a repo with gateway settings, and *services* None is an index that does
    not say it now: what it said then stands."""
    then, now = str(stored.get("fingerprint", "")), _names_stamp(services)
    if stored.get("routed") and services is not None:
        return then == now
    return then.partition(":")[0] == now.partition(":")[0]


def _stamp_holds(
    stamped: dict[str, str],
    prior: ContractStore,
    head: str | None,
    dirty_fp: str | None,
    config_fp: str,
    repo_path: Path,
) -> bool:
    """Whether the stored rows were read under today's settings and dirty tree.

    HEAD is checked by the caller: a moved HEAD can still keep the rows when no
    commit since touched a contract file. Anything unknown answers no.
    """
    return (
        prior.version == CONTRACTS_VERSION
        and head is not None
        and dirty_fp is not None
        and bool(stamped.get("head"))
        and stamped.get("config_fp") == config_fp
        and stamped.get(DIRTY_FP_KEY) == dirty_fp
        # Rows read before ingestion wrote wiki.db lack handler bindings and
        # code origins; once the index exists they are read again.
        and (stamped.get(INDEXED_KEY) == "1" or not _has_index(repo_path))
    )


async def _extract(
    repo_path: Path,
    alias: str,
    contract_config: ContractConfig,
    head: str | None,
    excludes: list[str],
    services: RepoServices,
    held: Mapping[str, bytes | None] | None = None,
    symbols: StoredSymbols | None = None,
) -> tuple[ContractStore, bool]:
    """The contracts of all of *repo_path*, matched within itself, and whether
    wiki.db was read. *held* is the files to read in place of a walk, *symbols* the
    stored ones the run already read.

    The caller writes them; this saves what each file held
    (``route_reads.pkl``, ``call_reads.pkl``, ``probe_hits.pkl``) for the next run."""
    from .contracts import _extract_one_repo, _RepoExtraction, link_contracts
    from .extractors import build_message_type_index
    from .extractors.base import make_exclude_predicate
    from .extractors.http.file_reads import CallReads, RouteReads
    from .extractors.masstransit import MessageTypeIndex
    from .network_probe import ProbeHits
    from .repo_index import WorkspaceIndex, open_repo_index
    from .service_names import build_service_name_map

    exclude = _with_repo_excludes(
        make_exclude_predicate(tuple(contract_config.exclude_globs)), excludes
    )
    repos = {alias: repo_path}
    message_types = (
        await asyncio.to_thread(
            build_message_type_index, repos, exclude, contract_config.contract_project_pattern
        )
        if contract_config.detect_topics
        else MessageTypeIndex()
    )
    # The symbols ingestion stored bind routes to handlers and give each end
    # its code origin; without an index the regex dialects stand alone.
    indexed = _has_index(repo_path)
    try:
        index = await open_repo_index(alias, repo_path, symbols)
    except LookupError:
        index = None  # wiki.db with no repository row: read without it
    workspace_index = WorkspaceIndex({alias: index} if index is not None else {})
    try:
        from .code_api import CodeSurface

        # What each file held when it was last read: the route table's read
        # (:mod:`.repo_routes`) left the routes, the previous run here the calls.
        cache_dir = repo_path / ".repowise"
        route_reads, call_reads = RouteReads(cache_dir), CallReads(cache_dir)
        probe_hits = ProbeHits(cache_dir)
        extraction = _RepoExtraction(
            contract_config=contract_config,
            exclude=exclude,
            code_surface=CodeSurface(),
            message_types=message_types,
            services_by_repo={alias: services},
            workspace_index=workspace_index,
            route_reads=route_reads,
            call_reads=call_reads,
            probe_hits=probe_hits,
            held=held,
        )
        contracts, stats = await _extract_one_repo(extraction, alias, repo_path)
    finally:
        await workspace_index.close()

    for kept in (route_reads, call_reads, probe_hits):
        await asyncio.to_thread(kept.save)
    names = await asyncio.to_thread(build_service_name_map, repos, None, {alias: services})
    matched = link_contracts(contracts, contract_config.service_bases, names, {alias: services})
    store = ContractStore(
        version=CONTRACTS_VERSION,
        generated_at=datetime.now(UTC).isoformat(),
        contracts=contracts,
        contract_links=matched.links,
        extraction_stats={alias: stats} if stats else {},
        service_links=matched.service_links,
        service_names=names.to_dict(_names_stamp(services)),
    )
    # Whether wiki.db was there to read, usable or not: an empty one is not
    # re-read on every run (see _stamp_holds).
    return store, indexed


def _repo_exclude_patterns(repo_path: Path) -> list[str]:
    """The repo's ``exclude_patterns`` from ``.repowise/config.yaml``, as the index reads them."""
    from repowise.core.repo_config import load_repo_config

    try:
        patterns = load_repo_config(repo_path).get("exclude_patterns") or []
    except Exception:
        return []  # a broken config is reported by the command that owns it
    return [str(p) for p in patterns] if isinstance(patterns, list) else []


def _with_repo_excludes(base: Callable[[str], bool], patterns: list[str]) -> Callable[[str], bool]:
    """*base*, plus the gitignore-style patterns the index's own walk skips."""
    if not patterns:
        return base
    from repowise.core.ingestion.traverser import _compile_gitignore

    spec = _compile_gitignore(patterns)
    return lambda rel: base(rel) or spec.match_file(rel)


def _has_index(repo_path: Path) -> bool:
    from .registry import repo_db_path

    return repo_db_path(repo_path).is_file()


def _read_quietly(path: Path) -> ContractStore | None:
    """The stored file, or None; a damaged one is simply re-extracted."""
    try:
        return ContractStore.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None
    except Exception as exc:
        _log.debug("unreadable %s, re-extracting: %r", path, exc)
        return None


@dataclass(frozen=True)
class _Relevance:
    """Which paths can change what extraction reads."""

    contract_config: ContractConfig

    @cached_property
    def extensions(self) -> frozenset[str]:
        """What the enabled extractors read; they load for the first path asked about,
        since most updates have none."""
        from .contracts import _enabled_extractors

        return frozenset(
            e.lower()
            for extractor in _enabled_extractors(self.contract_config)
            for e in extractor.source_extensions()
        )

    def __call__(self, rel_path: str) -> bool:
        """True for a file an extractor reads or a service-name source.

        Liberal on purpose: a false yes costs one re-extraction, a false no
        leaves the store stale.
        """
        from .service_names import SOURCES

        path = PurePosixPath(rel_path.replace("\\", "/"))
        if path.parts[:1] in ((".repowise",), (".repowise-workspace",)):
            return False  # repowise's own output, this file among it
        name = path.name
        if path.suffix.lower() in self.extensions:
            return True
        if name.lower() in (".gitignore", ".repowiseignore"):
            return True  # moves what the walk sees
        if name == "go.mod" and ".go" in self.extensions:
            return True  # says which directory an import, and so a route's handler, is in
        if name == "composer.json" and ".php" in self.extensions:
            return True  # the same, for a class
        if name == "Cargo.toml" and ".rs" in self.extensions:
            return True  # the same, for a crate, and so for the prefix a router is nested at
        parents = tuple(p.lower() for p in path.parts[:-1])
        return any(source.gates(name, parents) for source in SOURCES)


def _git_lines(repo_path: Path, args: list[str]) -> list[str] | None:
    """NUL-separated paths from one git call, relative to *repo_path*; None on failure."""
    from repowise.core.analysis.git_cli import run_git

    try:
        result = run_git(args, repo_path, timeout=60)
    except Exception:
        return None
    if result.returncode != 0:
        return None
    return [p for p in result.stdout.split("\0") if p]


def _dirty_fingerprint(repo_path: Path, relevant: _Relevance) -> str | None:
    """Hash of every uncommitted file that can hold a contract, path and bytes.

    Staged, unstaged, untracked and ignored alike: the service-name walk reads
    an ignored ``.env`` or compose override. An ignored directory is listed
    whole by ``--directory`` and skipped; the walks prune the usual ones
    (``node_modules``, ``.venv``, build output), and a source tree kept only in
    an ignored folder is the ceiling here. None when git cannot say, which
    forces a re-extraction.
    """
    changed = _git_lines(
        repo_path, ["diff", "--name-only", "--no-renames", "--relative", "-z", "HEAD"]
    )
    untracked = _git_lines(repo_path, ["ls-files", "--others", "--exclude-standard", "-z"])
    ignored = _git_lines(
        repo_path,
        ["ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"],
    )
    if changed is None or untracked is None or ignored is None:
        return None
    h = hashlib.sha256()
    for rel in sorted({*changed, *untracked, *ignored}):
        if rel.endswith("/") or not relevant(rel):
            continue
        try:
            digest = hashlib.sha256((repo_path / rel).read_bytes()).hexdigest()
        except OSError:
            digest = "missing"  # deleted in the tree
        h.update(json.dumps([rel, digest]).encode())
    return h.hexdigest()[:16]


def _tree_stands(repo_path: Path, excludes: list[str], walked: WalkedTree) -> bool:
    """Whether a walk now would take the files *walked* took, unchanged since it read them.

    Ceiling: a write between the two that keeps the size and puts the old time back.
    (Outside Windows the change time tells even that.)
    """
    from repowise.core.ingestion.traverser import FileTraverser, UnlistableDirectoryError

    try:
        now = FileTraverser(repo_path, extra_exclude_patterns=excludes, js_test_configs=False)
        return walked.listed is not None and now.listing() == walked.listed
    except (OSError, UnlistableDirectoryError):  # the step's own walk names the folder
        return False


def _commits_leave_contracts_alone(
    repo_path: Path, base: str, head: str, relevant: _Relevance
) -> bool:
    """True when no file between *base* and *head* can hold a contract."""
    paths = _git_lines(
        repo_path, ["diff", "--name-only", "--no-renames", "--relative", "-z", base, head]
    )
    return paths is not None and not any(relevant(p) for p in paths)


__all__ = [
    "DIRTY_FP_KEY",
    "RepoContractChange",
    "RepoContractsResult",
    "WalkedTree",
    "diff_repo_contracts",
    "repo_contract_config",
    "repo_contracts_path",
    "run_repo_contract_extraction",
]
