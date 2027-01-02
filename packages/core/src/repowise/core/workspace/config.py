"""Workspace configuration — dataclass and YAML persistence.

Pure data module with no CLI or DB dependencies. Handles the
``.repowise-workspace.yaml`` file at the workspace root.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from repowise.core.workspace.grouping import declared_group
from repowise.core.workspace.members import LeftOutMember, why_left_out

_log = logging.getLogger("repowise.workspace.config")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

WORKSPACE_CONFIG_FILENAME = ".repowise-workspace.yaml"

# Upper bound for the workspace walk in find_workspace_root, set by the test
# suite so unit tests never discover the developer's real workspace above
# their tmp_path (GIT_CEILING_DIRECTORIES-style).
WORKSPACE_CEILING_ENV_VAR = "REPOWISE_WORKSPACE_CEILING"
WORKSPACE_DATA_DIR = ".repowise-workspace"

# The files an update writes there. Named here, so that a reader that only looks
# for the files does not import the code that builds them.
BREAKING_CHANGES_FILENAME = "breaking_changes.json"
CONFORMANCE_FILENAME = "conformance.json"
CONTRACTS_FILENAME = "contracts.json"
SYSTEM_GRAPH_FILENAME = "system_graph.json"

CURRENT_VERSION = 1
# A ``Contracts`` directory name, with or without a dotted prefix (``Sample.Contracts``).
DEFAULT_CONTRACT_PROJECT_PATTERN = r"(?:.+\.)?contracts"


def sql_dialects(repo_paths: dict[str, Path]) -> dict[str, str | None]:
    """Current SQL dialect settings, including changes to local repo config."""
    from repowise.core.ingestion.special_handlers import _read_sql_dialect

    return {
        alias: _read_sql_dialect.__wrapped__(str(path.resolve()))
        for alias, path in repo_paths.items()
    }


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class RepoEntry:
    """One repository within a workspace."""

    path: str  # Relative to workspace root, POSIX-style forward slashes
    alias: str  # Unique short name
    is_primary: bool = False
    indexed_at: str | None = None  # ISO 8601 timestamp of last index
    last_commit_at_index: str | None = None  # Git SHA at last index
    # Free-form labels (e.g. "frontend", "tier:edge", "legacy") that group repos
    # for architecture conformance rules. A rule like ``frontend !-> db`` matches
    # by tag via ``tag:<name>``; every service node in this repo inherits these.
    # On a large estate a ``group:<name>`` tag also names the system the repo's
    # services are grouped under (see ``grouping.py``); other tags never do.
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"path": self.path, "alias": self.alias}
        if self.is_primary:
            d["is_primary"] = True
        if self.indexed_at is not None:
            d["indexed_at"] = self.indexed_at
        if self.last_commit_at_index is not None:
            d["last_commit_at_index"] = self.last_commit_at_index
        if self.tags:
            d["tags"] = list(self.tags)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RepoEntry:
        if "path" not in data or "alias" not in data:
            raise ValueError(f"RepoEntry requires 'path' and 'alias', got: {sorted(data.keys())}")
        return cls(
            path=str(data["path"]),
            alias=str(data["alias"]),
            is_primary=bool(data.get("is_primary", False)),
            indexed_at=data.get("indexed_at"),
            last_commit_at_index=data.get("last_commit_at_index"),
            tags=[str(t) for t in data.get("tags", [])],
        )


@dataclass
class ManualContractLink:
    """A manually declared cross-repo contract link in the workspace config."""

    from_repo: str
    to_repo: str
    contract_type: str  # "http" | "grpc" | "socket" | "topic" | "data" | "code" | "package"
    contract_id: str  # normalized contract ID
    from_role: str = "consumer"  # the from_repo's role

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_repo": self.from_repo,
            "to_repo": self.to_repo,
            "contract_type": self.contract_type,
            "contract_id": self.contract_id,
            "from_role": self.from_role,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ManualContractLink:
        return cls(
            from_repo=str(data["from_repo"]),
            to_repo=str(data["to_repo"]),
            contract_type=str(data["contract_type"]),
            contract_id=str(data["contract_id"]),
            from_role=str(data.get("from_role", "consumer")),
        )


def _strings(value: Any) -> list[str]:
    """*value* as a list of strings: one bare string is a list of one, null is empty."""
    return [str(v) for v in ([value] if isinstance(value, str) else value or [])]


def _valid_pattern(value: Any) -> str:
    """*value* as a contract project pattern, or the default when it is not a regex."""
    if value is None:
        return DEFAULT_CONTRACT_PROJECT_PATTERN
    try:
        re.compile(str(value))
    except re.error:
        _log.warning("Invalid contracts.contract_project_pattern %r; using the default", value)
        return DEFAULT_CONTRACT_PROJECT_PATTERN
    return str(value)


#: The cross-repo pass a contract setting feeds, declared on each
#: :class:`ContractConfig` field. Changing an extraction setting re-extracts
#: every repo; changing a matching setting re-links the stored contracts and
#: reads no repo. A new setting declares one or a test fails.
STAGE_EXTRACTION = "extraction"
STAGE_MATCHING = "matching"
_EXTRACTION = {"stage": STAGE_EXTRACTION}
_MATCHING = {"stage": STAGE_MATCHING}


@dataclass
class ContractConfig:
    """Configuration for contract detection (Phase 4)."""

    detect_http: bool = field(default=True, metadata=_EXTRACTION)
    detect_grpc: bool = field(default=True, metadata=_EXTRACTION)
    detect_socket: bool = field(default=True, metadata=_EXTRACTION)
    detect_topics: bool = field(default=True, metadata=_EXTRACTION)
    detect_data: bool = field(default=True, metadata=_EXTRACTION)
    #: A library's public API as a contract (``contract_type="code"``).
    detect_code_api: bool = field(default=True, metadata=_EXTRACTION)
    manual_links: list[ManualContractLink] = field(default_factory=list, metadata=_MATCHING)
    # Map a consumer base token or absolute host to the repo alias it targets,
    # so a ``fetch(`${API_BASE}/users`)`` whose base resolves to ``backend`` links
    # to that service as an exact match. Keys are env-var identifiers
    # (``API_BASE``, ``VITE_API_URL``) or hosts (``api.example.com``).
    service_bases: dict[str, str] = field(default_factory=dict, metadata=_MATCHING)
    # Extra glob patterns (added to the built-in test/spec defaults) whose files
    # are skipped during contract extraction.
    exclude_globs: list[str] = field(default_factory=list, metadata=_EXTRACTION)
    # A directory name matching this regex (in full, ignoring case) marks a .NET
    # project whose types are MassTransit message contracts.
    contract_project_pattern: str = field(
        default=DEFAULT_CONTRACT_PROJECT_PATTERN, metadata=_EXTRACTION
    )
    # Globs over ``groupId:artifactId`` (``com.acme:*-client``): Maven modules
    # that are published although no pom and no CI file Repowise reads shows it,
    # such as one a pipeline kept outside the repo uploads.
    published_maven_modules: list[str] = field(default_factory=list, metadata=_EXTRACTION)

    def stage_dict(self, stage: str) -> dict[str, Any]:
        """The :meth:`to_dict` entries whose field declares *stage*."""
        stages = {f.name: f.metadata.get("stage") for f in fields(self)}
        return {k: v for k, v in self.to_dict().items() if stages[k] == stage}

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "detect_http": self.detect_http,
            "detect_grpc": self.detect_grpc,
            "detect_socket": self.detect_socket,
            "detect_topics": self.detect_topics,
            "detect_data": self.detect_data,
            "detect_code_api": self.detect_code_api,
        }
        if self.manual_links:
            d["manual_links"] = [ml.to_dict() for ml in self.manual_links]
        if self.service_bases:
            d["service_bases"] = dict(self.service_bases)
        if self.exclude_globs:
            d["exclude_globs"] = list(self.exclude_globs)
        if self.contract_project_pattern != DEFAULT_CONTRACT_PROJECT_PATTERN:
            d["contract_project_pattern"] = self.contract_project_pattern
        if self.published_maven_modules:
            d["published_maven_modules"] = list(self.published_maven_modules)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ContractConfig:
        manual = [ManualContractLink.from_dict(ml) for ml in data.get("manual_links", [])]
        return cls(
            detect_http=bool(data.get("detect_http", True)),
            detect_grpc=bool(data.get("detect_grpc", True)),
            detect_socket=bool(data.get("detect_socket", True)),
            detect_topics=bool(data.get("detect_topics", True)),
            detect_data=bool(data.get("detect_data", True)),
            detect_code_api=bool(data.get("detect_code_api", True)),
            manual_links=manual,
            service_bases={str(k): str(v) for k, v in data.get("service_bases", {}).items()},
            exclude_globs=[str(g) for g in data.get("exclude_globs", [])],
            contract_project_pattern=_valid_pattern(data.get("contract_project_pattern")),
            published_maven_modules=_strings(data.get("published_maven_modules")),
        )


@dataclass
class ConformanceRule:
    """One architecture conformance rule: a dependency *source* may or may not
    depend on a *target*.

    ``source`` and ``target`` are **matchers** resolved against system-graph
    service nodes (see :mod:`repowise.core.workspace.conformance`):

    * ``"*"`` — any service
    * ``"tag:<name>"`` — every service whose repo carries that tag
    * any other string — a glob matched against the node id, repo alias, and
      display name (so ``"frontend"`` matches a repo and ``"api::*"`` a service)

    ``allow=False`` (the default) is a *deny* rule: a structural dependency from
    a matching source to a matching target is a violation. ``allow=True`` is an
    *exception* that whitelists an otherwise-denied edge (e.g. deny ``* !-> db``
    but allow ``migrations -> db``).
    """

    source: str
    target: str
    allow: bool = False
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"source": self.source, "target": self.target}
        if self.allow:
            d["allow"] = True
        if self.description:
            d["description"] = self.description
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ConformanceRule:
        if "source" not in data or "target" not in data:
            raise ValueError(
                f"ConformanceRule requires 'source' and 'target', got: {sorted(data.keys())}"
            )
        return cls(
            source=str(data["source"]),
            target=str(data["target"]),
            allow=bool(data.get("allow", False)),
            description=str(data.get("description", "")),
        )


@dataclass
class ConformanceConfig:
    """Architecture conformance rules for the workspace (Phase 5)."""

    rules: list[ConformanceRule] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"rules": [r.to_dict() for r in self.rules]}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ConformanceConfig:
        return cls(rules=[ConformanceRule.from_dict(r) for r in data.get("rules", [])])


@dataclass
class WorkspaceConfig:
    """Workspace-level configuration stored in ``.repowise-workspace.yaml``."""

    version: int = CURRENT_VERSION
    repos: list[RepoEntry] = field(default_factory=list)
    default_repo: str | None = None
    contracts: ContractConfig = field(default_factory=ContractConfig)
    conformance: ConformanceConfig = field(default_factory=ConformanceConfig)
    #: Listed in the file, but not worked on here: not in ``repos``, kept on save.
    left_out: list[LeftOutMember] = field(default_factory=list)

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """Convert to a plain dict suitable for ``yaml.dump``."""
        d: dict[str, Any] = {
            "version": self.version,
            "default_repo": self.default_repo,
            "repos": [r.to_dict() for r in self.listed],
        }
        # Only include contracts section if non-default. Compared whole, so a
        # setting added later is never dropped from the file on save.
        contracts_d = self.contracts.to_dict()
        if contracts_d != ContractConfig().to_dict():
            d["contracts"] = contracts_d
        # Only include conformance section when rules are declared.
        if self.conformance.rules:
            d["conformance"] = self.conformance.to_dict()
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorkspaceConfig:
        """Construct from a parsed YAML dict."""
        version = int(data.get("version", CURRENT_VERSION))
        default_repo = data.get("default_repo")

        repos: list[RepoEntry] = []
        for entry in data.get("repos", []):
            repos.append(RepoEntry.from_dict(entry))

        contracts = ContractConfig.from_dict(data.get("contracts", {}))
        conformance = ConformanceConfig.from_dict(data.get("conformance", {}))

        return cls(
            version=version,
            repos=repos,
            default_repo=str(default_repo) if default_repo else None,
            contracts=contracts,
            conformance=conformance,
        )

    def analysis_fingerprint(self, workspace_root: Path | None = None) -> str:
        """Hash of the settings the cross-repo analysis reads.

        Compared with the one the last analysis run stamped, so editing the
        ``contracts:`` or ``conformance:`` block, a repo's declared service
        group (its ``group:<name>`` tag) or a repo's ``sql_dialect`` (when
        *workspace_root* is given) re-runs it with no repo changed. Other tags
        stay out, so editing a conformance tag never forces a re-analysis.
        """
        payload: list[Any] = [self.contracts.to_dict(), self.conformance.to_dict()]
        if workspace_root is not None:
            dialects = sql_dialects({r.alias: workspace_root / r.path for r in self.repos})
            if any(dialects.values()):  # only when set, so every other workspace keeps its stamp
                payload.append(dialects)
        groups = {r.alias: name for r in self.repos if (name := declared_group(r.tags))}
        if groups:  # only when declared, so every other workspace keeps its stamp
            payload.append(groups)
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]

    def save(self, workspace_root: Path) -> Path:
        """Write config to ``workspace_root / .repowise-workspace.yaml``.

        Returns the path to the written file.
        """
        config_path = workspace_root / WORKSPACE_CONFIG_FILENAME
        self._warn_if_dropping_repos(config_path)
        content = yaml.dump(
            self.to_dict(),
            default_flow_style=False,
            sort_keys=False,
            allow_unicode=True,
        )
        config_path.write_text(content, encoding="utf-8")
        return config_path

    def _warn_if_dropping_repos(self, config_path: Path) -> None:
        """Log loudly when this write removes repos the file already had.

        Every caller that saves for an unrelated reason (syncing a commit
        stamp, adding a repo) goes through here, so a partial failure that
        silently shrank the workspace leaves a trace instead of nothing. This
        does not block the write — a removal may well be intended.
        """
        if not config_path.is_file():
            return
        try:
            existing = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            previous = {
                str(e.get("alias") or e.get("path"))
                for e in existing.get("repos", [])
                if isinstance(e, dict)
            }
        except Exception:
            _log.warning("Could not read %s before overwriting it", config_path, exc_info=True)
            return
        kept = {e.alias for e in self.listed}
        dropped = previous - kept
        if dropped:
            _log.warning(
                "Writing %s with %d repo(s), down from %d, dropping: %s",
                config_path,
                len(kept),
                len(previous),
                ", ".join(sorted(dropped)),
            )

    @classmethod
    def load(cls, workspace_root: Path) -> WorkspaceConfig:
        """Load from ``workspace_root / .repowise-workspace.yaml``.

        ``repos`` holds the members to work on, ``left_out`` the others (see
        :func:`why_left_out`).

        Raises :class:`FileNotFoundError` if the config file does not exist,
        and :class:`yaml.YAMLError` naming it when it does not parse.
        """
        from repowise.core.config_text import load_yaml

        config_path = workspace_root / WORKSPACE_CONFIG_FILENAME
        if not config_path.is_file():
            raise FileNotFoundError(f"Workspace config not found: {config_path}")
        text = config_path.read_text(encoding="utf-8")
        try:
            data = load_yaml(text, config_path) or {}
        except yaml.YAMLError as exc:
            raise yaml.YAMLError(f"Could not parse {config_path}: {exc}") from exc
        config = cls.from_dict(data)
        listed, config.repos = config.repos, []
        for position, entry in enumerate(listed):
            reason = why_left_out(workspace_root, entry)
            if reason is None:
                config.repos.append(entry)
            else:
                config.left_out.append(LeftOutMember(entry, position, reason))
        return config

    # ------------------------------------------------------------------
    # Query helpers
    # ------------------------------------------------------------------

    @property
    def listed(self) -> list[RepoEntry]:
        """Every member the file lists, in its order, worked on here or not."""
        listed = list(self.repos)
        for member in self.left_out:
            listed.insert(member.position, member.entry)
        return listed

    def get_repo(self, alias: str) -> RepoEntry | None:
        """Find a repo by alias. Returns ``None`` if not found."""
        for repo in self.repos:
            if repo.alias == alias:
                return repo
        return None

    def get_left_out(self, alias: str) -> LeftOutMember | None:
        """The listed member *alias* that is not worked on here, or ``None``."""
        return next((m for m in self.left_out if m.entry.alias == alias), None)

    def get_primary(self) -> RepoEntry | None:
        """Return the primary/default repo entry, or ``None``."""
        if self.default_repo:
            found = self.get_repo(self.default_repo)
            if found:
                return found
        # Fallback: first repo marked as primary
        for repo in self.repos:
            if repo.is_primary:
                return repo
        # Fallback: first repo
        return self.repos[0] if self.repos else None

    def repo_paths(self, workspace_root: Path) -> list[Path]:
        """Return absolute resolved paths for all repos."""
        root = Path(workspace_root).resolve()
        return [(root / entry.path).resolve() for entry in self.repos]

    def repo_aliases(self) -> list[str]:
        """Return all repo aliases in order."""
        return [r.alias for r in self.repos]

    def alias_for_path(self, workspace_root: Path, repo_path: Path | str) -> str | None:
        """The alias of the member checked out at *repo_path*, or ``None``."""
        target = Path(repo_path).resolve()
        root = Path(workspace_root)
        return next((e.alias for e in self.repos if (root / e.path).resolve() == target), None)

    # ------------------------------------------------------------------
    # Mutation helpers
    # ------------------------------------------------------------------

    def add_repo(self, entry: RepoEntry) -> None:
        """Add a repo entry. Raises ``ValueError`` if alias already exists."""
        if self.get_repo(entry.alias) is not None or self.get_left_out(entry.alias) is not None:
            raise ValueError(f"Repo alias already exists: {entry.alias}")
        self.repos.append(entry)

    def remove_repo(self, alias: str) -> RepoEntry | None:
        """Remove a repo by alias. Returns the removed entry or ``None``."""
        for at, removed in enumerate(self.listed):
            if removed.alias != alias:
                continue
            self.repos = [r for r in self.repos if r is not removed]
            self.left_out = [
                replace(m, position=m.position - (m.position > at))
                for m in self.left_out
                if m.entry is not removed
            ]
            if self.default_repo == alias:
                self.default_repo = self.repos[0].alias if self.repos else None
            return removed
        return None


# ---------------------------------------------------------------------------
# Workspace root detection
# ---------------------------------------------------------------------------


def find_workspace_root(start: Path | None = None, *, any_repo: bool = False) -> Path | None:
    """Walk up from *start* (default: cwd) looking for ``.repowise-workspace.yaml``.

    Returns the directory containing the file, or ``None`` if not found.
    Stops at the filesystem root, or at the directory named by the
    ``REPOWISE_WORKSPACE_CEILING`` environment variable: the ceiling
    directory itself is still checked, but the walk does not ascend past it.

    A git repository of its own wins over a workspace above it: when the
    nearest enclosing git root sits below the workspace root and is not one
    of its members, *start* belongs to that repository and this returns
    ``None``. A member, a git repo holding members, or a directory under the
    workspace root's own git checkout, still resolves to the workspace.
    ``any_repo=True`` skips that rule, for commands that manage the
    workspace itself (adding the repo you stand in, for one).
    """
    ceiling = os.environ.get(WORKSPACE_CEILING_ENV_VAR)
    ceiling_dir = Path(ceiling).resolve() if ceiling else None
    current = (start or Path.cwd()).resolve()
    git_root: Path | None = None
    while True:
        if (current / WORKSPACE_CONFIG_FILENAME).is_file():
            return current if any_repo or _owns_git_root(current, git_root) else None
        if git_root is None and (current / ".git").exists():
            git_root = current
        if ceiling_dir is not None and current == ceiling_dir:
            return None  # ceiling: the directory itself was checked
        parent = current.parent
        if parent == current:
            return None  # reached filesystem root
        current = parent


def member_alias(repo_root: Path) -> str | None:
    """What the workspace around *repo_root* calls it, None for a repo that is no member."""
    ws_root = find_workspace_root(repo_root)
    if ws_root is None:
        return None
    try:
        return WorkspaceConfig.load(ws_root).alias_for_path(ws_root, repo_root)
    except Exception:  # any broken config: callers report it as before
        return None


def _member_paths(ws_root: Path) -> Mapping[Path, str]:
    """The alias of each member of the workspace at *ws_root*, by its resolved path. Kept per state
    of its file: tool calls ask each time, and a long list is slow to parse."""
    stat = (ws_root / WORKSPACE_CONFIG_FILENAME).stat()
    return _member_paths_at(ws_root, stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=16)
def _member_paths_at(ws_root: Path, _mtime_ns: int, _size: int) -> Mapping[Path, str]:
    return {(ws_root / e.path).resolve(): e.alias for e in WorkspaceConfig.load(ws_root).listed}


def workspace_member(repo_path: Path | str) -> tuple[Path, str] | None:
    """The workspace root and the alias of *repo_path* in it; None when it is no member.

    The repo a workspace file sits in need not be one of its members.
    """
    ws_root = find_workspace_root(Path(repo_path))
    alias = _member_paths(ws_root).get(Path(repo_path).resolve()) if ws_root else None
    return (ws_root, alias) if ws_root and alias else None


def in_repo_contracts(repo_path: Path | str) -> bool | None:
    """Whether *repo_path* keeps contracts of its own: ``contracts.in_repo``, resolved.

    Unset, a workspace member has none: its workspace already links the calls
    inside it. None when a config does not parse, which the commands that own
    it report: nothing is written then, and nothing stored is removed.
    """
    from repowise.core.settings.model import Source
    from repowise.core.settings.writers import current

    try:
        setting = current(repo_path, "contracts.in_repo")
        if setting.source is Source.DEFAULT and workspace_member(repo_path):
            return False
    except Exception:
        return None
    return bool(setting.value)


def in_repo_contracts_on(repo_path: Path | str) -> bool:
    """:func:`in_repo_contracts` for a reader: rows an earlier run left are shown only on a yes."""
    return in_repo_contracts(repo_path) is True


def _owns_git_root(ws_root: Path, git_root: Path | None) -> bool:
    """Whether the workspace at *ws_root* covers the nearest *git_root* below it."""
    if git_root is None or git_root == ws_root:
        return True
    try:
        members = _member_paths(ws_root)
    except Exception:  # any broken config: callers report it as before
        return True
    # The git root is a member, or a monorepo whose subfolders are members.
    return any(member.is_relative_to(git_root) for member in members)


def ensure_workspace_data_dir(workspace_root: Path) -> Path:
    """Create the ``.repowise-workspace/`` data directory if it doesn't exist.

    This directory holds workspace-level artifacts (overlay graph, cross-repo
    analysis results). Distinct from the config file.
    """
    data_dir = workspace_root / WORKSPACE_DATA_DIR
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir
