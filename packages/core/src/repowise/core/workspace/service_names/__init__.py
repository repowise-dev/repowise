"""The service-name map: which workspace repo serves a hostname or logical service name.

A consumer calls ``http://catalogue:8080/...`` or ``${CATALOGUE_URL}/...``; the
deploy and framework config in the workspace says which repo that is. Each
source in :data:`SOURCES` reads a few config files (gated by file name, found in
one pruned walk per repo plus the workspace root's own files) and states
:class:`.base.Claim` rows; :func:`build_service_name_map` turns them into one
entry per name, recording the source and file that produced it.

A gateway source states route claims instead: a path prefix one gateway
forwards to a named service. They resolve after the host map into
:class:`GatewayRoute` rows, which the matcher applies as path rewrites and
draws as gateway-to-service edges.

A name two sources (or two files) place in different repos is dropped rather
than guessed. Manual ``contracts.service_bases`` entries are not part of the map:
the matcher (:func:`..matching.http.annotate_consumer_targets`) consults them
first, so a configured entry always wins.

Adding a source is one module declaring a :class:`.base.ServiceNameSource` and
one line in :data:`SOURCES`, kept sorted by name.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import posixpath
import subprocess
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from repowise.core.analysis.git_cli import run_git
from repowise.core.build_units.names import assign_names
from repowise.core.build_units.services import NO_SERVICES, RepoServices
from repowise.core.code_origin import CodeOrigin, code_origin
from repowise.core.fs_walk import PRUNED_DIRS, walk_repo
from repowise.core.ingestion.languages.registry import REGISTRY

from . import (
    apim,
    aspire,
    compose,
    dockerfile,
    dotnet_launch,
    env_file,
    k8s_service,
    k8s_workload,
    nginx,
    ocelot,
    platform,
    spring,
    spring_base_path,
    spring_gateway,
    terraform,
    yarp,
    yarp_forwarder,
)
from .base import (
    ENV,
    HOST,
    LOCAL,
    PORT,
    Claim,
    Image,
    Route,
    ServiceNameSource,
    SourceFile,
    Workload,
)

_log = logging.getLogger("repowise.workspace.service_names")

SOURCES: tuple[ServiceNameSource, ...] = (
    apim.SOURCE,
    aspire.SOURCE,
    compose.SOURCE,
    dockerfile.SOURCE,
    dotnet_launch.SOURCE,
    env_file.SOURCE,
    k8s_service.SOURCE,
    k8s_workload.SOURCE,
    nginx.SOURCE,
    ocelot.SOURCE,
    platform.PLATFORM,
    platform.PROCFILE,
    platform.SAM,
    spring.SOURCE,
    spring_base_path.SOURCE,
    spring_gateway.SOURCE,
    terraform.SOURCE,
    yarp.SOURCE,
    yarp_forwarder.SOURCE,
)

# Test, example and build-output trees declare services that are not the
# workspace's: an example compose file or a test application.yml would map a
# real name to the wrong repo.
_PRUNE = PRUNED_DIRS | {
    "test",
    "tests",
    "__tests__",
    "testdata",
    "fixtures",
    "e2e",
    "example",
    "examples",
    "sample",
    "samples",
    "bin",
    "obj",
    "target",
    "dist",
    "build",
}
# The same question asked of each gated file, by the shared classifier: a
# compose file under ``docs/``, ``demo/`` or ``e2e-tests/`` describes a stack
# that is not the deployed one. ``_PRUNE`` stays as the walk's prune; it also
# skips a nested ``example/`` or ``demo/``, which this rule counts only at the root.
_NOT_DEPLOYED: frozenset[CodeOrigin] = frozenset({"test", "docs_example", "vendored", "generated", "data"})
#: A CI image or a dev tool's compose file runs nothing of the system either. Only
#: workloads and images ask: a host name such a file gives is still right.
_NOT_RUN: frozenset[CodeOrigin] = _NOT_DEPLOYED | {"tooling"}
#: The container an editor opens the repo in.
_EDITOR_FOLDER = ".devcontainer"
_CODE_SUFFIXES = tuple(REGISTRY.all_code_extensions())
#: Where Quarkus and other Maven projects keep a module's Dockerfiles.
_MAVEN_DOCKER = "/src/main/docker"
_MAX_BYTES = 512_000


@dataclass(frozen=True)
class BasePath:
    """Every route the *module* of *repo* serves sits under *path*.

    *module* is the module directory relative to the repo root (posix, ``""``
    for the whole repo); *source* and *file* say where it was read.
    """

    repo: str
    module: str
    path: str
    source: str
    file: str


@dataclass(frozen=True)
class ServiceName:
    """One resolved name: the repo serving it and the source and file that said so."""

    name: str
    kind: str
    repo: str
    source: str
    file: str
    #: An :data:`.base.ENV` entry: the path its value carries after the host, ``""`` for
    #: none; None where it is not read or the files that set the key disagree on it.
    value_path: str | None = None
    #: The service of *repo* that has the name, ``""`` for the repo itself; None where
    #: no file says it or two files say different ones.
    service: str | None = None


@dataclass(frozen=True)
class GatewayRoute:
    """A path prefix the *gateway* repo forwards to *repo*, rewritten to *upstream*.

    *name* is the service the route names, *source* and *file* say where it was read.
    A route whose forwarded path is unknown (``upstream`` None) rewrites nothing but
    still shadows shorter prefixes; one whose target is unknown or disputed has
    ``repo`` ``""`` and draws no edge either.

    *gateway_service* and *service* are the services at its two ends, ``""`` for the repo
    itself and None where it is not known. A route to a service of the gateway's own repo
    always has both.
    """

    gateway: str
    prefix: str
    upstream: str | None
    repo: str
    name: str
    source: str
    file: str
    gateway_service: str | None = None
    service: str | None = None


@dataclass(frozen=True)
class DeployedWorkload:
    """One :class:`.base.Workload`, its paths relative to the repo *code_repo* that holds them.

    *repo* holds the deploy *file*, None for a file at the workspace root.
    """

    name: str
    source: str
    file: str
    repo: str | None = None
    code_repo: str | None = None
    folder: str | None = None
    dockerfile: str | None = None
    image: str = ""
    command: str = ""
    schedule: str = ""
    once: bool = False
    ports: tuple[int, ...] = ()
    host_ports: tuple[int, ...] = ()
    hosts: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class BuiltImage:
    """One Dockerfile of *repo*: *file* and the *folder* of the code it ships, repo-relative.

    *own_code* says the Dockerfile's folder holds code at any depth: a folder with a
    Dockerfile and settings only packages a program from elsewhere.
    """

    repo: str
    file: str
    folder: str
    base: str
    command: str = ""
    ports: tuple[int, ...] = ()
    own_code: bool = False


@dataclass
class ServiceNameMap:
    """Names to repos, by kind (:data:`.base.HOST` or :data:`.base.ENV`)."""

    entries: dict[tuple[str, str], ServiceName] = field(default_factory=dict)
    #: Every workspace repo alias the map was built over.
    repos: frozenset[str] = frozenset()
    #: Server base paths (a Spring context-path), one per repo module.
    base_paths: tuple[BasePath, ...] = ()
    #: Names claimed for more than one repo, and those repos: left unmapped.
    ambiguous: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)
    #: Gateway routes, one per gateway and prefix.
    routes: tuple[GatewayRoute, ...] = ()
    #: Whether any file states a route, also one whose gateway or target has no place here.
    routed: bool = False
    #: What the deploy files start, and what the Dockerfiles build.
    workloads: tuple[DeployedWorkload, ...] = ()
    images: tuple[BuiltImage, ...] = ()
    #: Files that could not be read, or that a source failed on: what they say is missing here.
    unread: tuple[str, ...] = ()

    def lookup(self, name: str, kind: str = HOST) -> ServiceName | None:
        return self.entries.get((kind, name.lower()))

    def route_for(
        self, gateway: str, path: str, service: str | None = None
    ) -> tuple[GatewayRoute, str] | None:
        """The longest route *gateway* forwards *path* (lowercase) under, and the path it forwards.

        *service* is the service of the repo *gateway* the call reaches, None when it is
        not known. A call that reaches a gateway's own service travels that gateway's
        routes, and one that reaches another service travels none. Where that is not
        certain, a call travels only what the gateways it may reach agree on, and only
        to another repo.

        Ceiling: Spring Cloud Gateway picks the first route in its own order, not
        the longest prefix; longest-prefix is the reading that holds whenever a
        more specific route is listed before a broader one, as is usual.
        """
        routes, certain = self._travelled(gateway, service)
        under = [r for r in routes if path == r.prefix or path.startswith(r.prefix + "/")]
        longest = max((len(r.prefix) for r in under), default=0)
        ways = _ways(r for r in under if len(r.prefix) == longest)
        if len(ways) != 1:
            return None  # none, or two gateways of the repo send it two ways
        [best] = ways.values()
        if best.upstream is None or not best.repo or (not certain and best.repo == gateway):
            return None
        return best, (best.upstream + path[len(best.prefix) :]) or "/"

    def _travelled(self, gateway: str, service: str | None) -> tuple[list[GatewayRoute], bool]:
        """The routes a call to *service* of *gateway* may travel, and whether it is certain
        that it reaches their gateway."""
        routes = [r for r in self.routes if r.gateway == gateway]
        reached = [r for r in routes if within(r.gateway_service, service)]
        if reached or service is None:
            return reached or routes, bool(reached)
        # Settings kept in no service, or in a folder around the one reached.
        around = [r for r in routes if not r.gateway_service or within(service, r.gateway_service)]
        return around, False

    def for_repo(self, repo: str) -> ServiceNameMap:
        """The rows about *repo*, with nothing that was read from a file outside it.

        A name placed in it by such a file is kept without the file and its path:
        that the name is *repo*, and which service of it, is about *repo*. So is the
        service a route of its own gateway leads to. A name claimed for several repos
        stays out, as the map does not hold what each of them said.
        """

        def own(file: str) -> bool:
            return file.startswith(f"{repo}/")

        def entry(e: ServiceName) -> ServiceName:
            return e if own(e.file) else replace(e, file="", value_path=None)

        def workload(w: DeployedWorkload) -> DeployedWorkload:
            if w.code_repo in (repo, None):
                return w
            return replace(w, code_repo=None, folder=None, dockerfile=None)

        return ServiceNameMap(
            entries={key: entry(e) for key, e in self.entries.items() if e.repo == repo},
            repos=frozenset({repo}),
            base_paths=tuple(b for b in self.base_paths if b.repo == repo and own(b.file)),
            routes=tuple(
                r if r.repo in (repo, "") else replace(r, repo="", service=None)
                for r in self.routes
                if r.gateway == repo and own(r.file)
            ),
            workloads=tuple(workload(w) for w in self.workloads if w.repo == repo),
            images=tuple(i for i in self.images if i.repo == repo),
        )

    def to_dict(self, fingerprint: str = "") -> dict[str, Any]:
        return {
            "fingerprint": fingerprint,
            "base_paths": [asdict(b) for b in self.base_paths],
            "repos": sorted(self.repos),
            "entries": [asdict(e) for _, e in sorted(self.entries.items())],
            "routes": [asdict(r) for r in self.routes],
            "routed": self.routed,
            "workloads": [_given(w) for w in self.workloads],
            "images": [_given(i) for i in self.images],
            "unread": list(self.unread),
            "ambiguous": [[*key, list(repos)] for key, repos in sorted(self.ambiguous.items())],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ServiceNameMap:
        entries = [ServiceName(**e) for e in data.get("entries", [])]
        return cls(
            base_paths=tuple(BasePath(**b) for b in data.get("base_paths", [])),
            entries={(e.kind, e.name): e for e in entries},
            repos=frozenset(data.get("repos", [])),
            routes=tuple(GatewayRoute(**r) for r in data.get("routes", [])),
            routed=bool(data.get("routed")),
            ambiguous={(k, n): tuple(r) for k, n, r in data.get("ambiguous", [])},
            workloads=tuple(
                DeployedWorkload(**{**_tuples(w), "hosts": tuple(map(tuple, w.get("hosts", [])))})
                for w in data.get("workloads", [])
            ),
            images=tuple(BuiltImage(**_tuples(i)) for i in data.get("images", [])),
            unread=tuple(data.get("unread", [])),
        )


def _given(row: DeployedWorkload | BuiltImage) -> dict[str, Any]:
    """*row* without what the file does not say: most workloads set few of the keys."""
    return {k: v for k, v in asdict(row).items() if v or k in ("name", "folder", "base")}


def _tuples(row: dict[str, Any]) -> dict[str, Any]:
    return {k: tuple(v) if isinstance(v, list) else v for k, v in row.items()}


def within(service: str | None, folder: str | None) -> bool:
    """Whether *service* is *folder* or lies in it: an image built from ``orders`` runs the
    code of ``orders/app``. False when either is not known."""
    if service is None or folder is None:
        return False
    return service == folder or (folder != "" and service.startswith(folder + "/"))


def _own_name(services: RepoServices, path: str) -> str:
    """What the service at *path* is called when no other is asked: ``RepoServices.name_of``
    calls the second of two ``orders`` by its folder, which hides that both are."""
    return assign_names({path: services.packages.get(path, "")})[path]


def services_fingerprint(services: RepoServices) -> str:
    """Which services a repo has and what each is called: what places a name in one."""
    named = [(path, _own_name(services, path)) for path in services.paths]
    return hashlib.sha256(json.dumps(named).encode()).hexdigest()[:16]


def service_names_fingerprint(
    heads: dict[str, str | None],
    workspace_root: Path | None,
    services_by_repo: Mapping[str, RepoServices] | None = None,
) -> str:
    """What the map depends on when every repo is clean: each repo's HEAD and
    services, the workspace root's gated files, the registered sources, and the
    fields of an entry and the folders the walk leaves out, so a map stored by
    another rule is built again."""
    root_files: list[tuple[str, int, int]] = []
    if workspace_root is not None:
        try:
            for p in sorted(workspace_root.iterdir()):
                if p.is_file() and any(s.gates(p.name, ()) for s in SOURCES):
                    st = p.stat()
                    root_files.append((p.name, st.st_size, st.st_mtime_ns))
        except OSError:
            pass
    payload = [
        sorted(heads.items()),
        root_files,
        [s.name for s in SOURCES],
        _FOLDERS_READ,
        [
            f.name
            for row in (ServiceName, GatewayRoute, DeployedWorkload, BuiltImage)
            for f in fields(row)
        ],
        sorted((a, services_fingerprint(s)) for a, s in (services_by_repo or {}).items()),
    ]
    return hashlib.sha256(json.dumps(payload, default=str).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class _Found:
    source: ServiceNameSource
    claim: Claim
    file_repo: str | None
    evidence: str


@dataclass
class _Reading:
    """What the files of the workspace say, before any of it is placed."""

    names: list[_Found] = field(default_factory=list)
    #: ``(source, workload, file, repo of the file)``.
    workloads: list[tuple[str, Workload, str, str | None]] = field(default_factory=list)
    images: list[BuiltImage] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)


def _read(path: Path) -> str | None:
    try:
        if path.stat().st_size > _MAX_BYTES:
            return None
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None


def _claims_in(
    path: Path, parent_dirs: tuple[str, ...]
) -> tuple[list[tuple[ServiceNameSource, Claim | Workload | Image]], bool]:
    """What the sources read in the file, and whether it or one of them failed."""
    failed = False
    out: list[tuple[ServiceNameSource, Claim | Workload | Image]] = []
    text: str | None = None
    for source in SOURCES:
        if not source.gates(path.name, parent_dirs):
            continue
        if text is None and (text := _read(path)) is None:  # once, however many sources gate it
            _log.warning("Skipped %s: too large or not readable", path)
            return out, True
        if source.marker and source.marker not in text:
            continue
        try:
            claims = list(source.read(SourceFile(path, text)))
        except Exception as exc:  # one odd file must not cost the others
            _log.warning("Skipped %s: %s failed on it (%s)", path, source.name, type(exc).__name__)
            failed = True
        else:
            out.extend((source, c) for c in claims)
    return out, failed


#: Which folders the walk reads. Reword it when that changes: stored maps are built again.
_FOLDERS_READ = "not ignored by git"


def _ignored_folders(root: Path) -> set[str]:
    """The folders git ignores as a whole under *root*, relative to it; none when git cannot say.

    A folder of scratch copies or build output holds no config of this system. One git
    tracks a file in, or whose files are ignored one by one (``deploy/.env``), is not among them.
    """
    listing = ["ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z"]
    try:
        result = run_git(listing, root)
    except (OSError, subprocess.SubprocessError):
        return set()
    listed = result.stdout.split("\0") if result.returncode == 0 else []
    if "./" in listed:  # a member in a folder that the repository around it ignores
        return set()
    # Git names a folder without other files too, and then each ignored file in it.
    looked_into = {posixpath.dirname(path.rstrip("/")) for path in listed}
    return {path[:-1] for path in listed if path.endswith("/")} - looked_into


def _walk(alias: str, root: Path, out: _Reading) -> None:
    code_folders: set[str] = set()
    images: list[tuple[str, Image]] = []
    ignored = _ignored_folders(root)
    folders = walk_repo(
        root,
        prune_dirs=_PRUNE,
        prune=lambda path: path.relative_to(root).as_posix() in ignored,
    )
    for dirpath, _dirs, filenames in folders:
        rel_dir = dirpath.relative_to(root)
        parents = tuple(p.lower() for p in rel_dir.parts)
        if any(name.endswith(_CODE_SUFFIXES) for name in filenames):
            code_folders.add(_posix(rel_dir))
        for filename in sorted(filenames):
            claims, failed = _claims_in(dirpath / filename, parents)
            if not claims and not failed:
                continue
            rel = (rel_dir / filename).as_posix()
            origin = code_origin(rel, repo_root=root)
            if origin in _NOT_DEPLOYED:
                continue
            if failed:
                out.unread.append(f"{alias}/{rel}")
            for source, claim in claims:
                if isinstance(claim, Claim):
                    out.names.append(_Found(source, claim, alias, f"{alias}/{rel}"))
                elif origin in _NOT_RUN or _EDITOR_FOLDER in parents:
                    continue
                elif isinstance(claim, Workload):
                    out.workloads.append((source.name, claim, f"{alias}/{rel}", alias))
                else:
                    images.append((rel, claim))
    out.images.extend(
        BuiltImage(
            repo=alias,
            file=rel,
            folder=_code_folder(posixpath.dirname(rel), code_folders),
            base=image.base,
            command=image.command,
            ports=image.ports,
            own_code=_holds_code(posixpath.dirname(rel), code_folders),
        )
        for rel, image in images
    )


def _posix(rel: Path) -> str:
    return "" if rel == Path() else rel.as_posix()


def _code_folder(folder: str, code_folders: set[str]) -> str:
    """The folder whose code the Dockerfile in *folder* builds: itself when it holds code.

    Else the nearest folder above that does (``docker/`` builds the repo), but not one
    that only groups others: ``src`` is no program for holding ``src/cart``. A Maven
    module's ``src/main/docker`` builds the module, whatever scripts it holds.
    """
    if f"/{folder}".endswith(_MAVEN_DOCKER):
        module = folder[: -len(_MAVEN_DOCKER)]
        if _holds_code(module, code_folders):
            return module
    above = folder
    while above and not _holds_code(above, code_folders):
        above = posixpath.dirname(above)
    return above if not above or above in code_folders else folder


def _holds_code(folder: str, code_folders: set[str]) -> bool:
    return any(c == folder or not folder or c.startswith(f"{folder}/") for c in code_folders)


def _workspace_root_files(workspace_root: Path, out: _Reading) -> None:
    """Claims in files at the workspace root itself, where a whole-estate compose file lives."""
    try:
        entries = sorted(p for p in workspace_root.iterdir() if p.is_file())
    except OSError:
        return
    for path in entries:
        claims, failed = _claims_in(path, ())
        if failed:
            out.unread.append(path.name)
        for source, claim in claims:
            if isinstance(claim, Claim):
                out.names.append(_Found(source, claim, None, path.name))
            elif isinstance(claim, Workload):
                out.workloads.append((source.name, claim, path.name, None))


def _path_key(path: Path) -> str:
    # Case-insensitive on every OS: an AppHost or compose file written on
    # Windows names ``../Catalog.API`` for a checkout that may be ``catalog.api``.
    return os.path.abspath(path).casefold()


class _Resolver:
    def __init__(
        self, repo_paths: dict[str, Path], services: Mapping[str, RepoServices] | None = None
    ) -> None:
        self._services = services or {}
        self.roots = sorted(
            ((_path_key(p), a) for a, p in repo_paths.items()),
            key=lambda r: -len(r[0]),
        )
        self.aliases = {a.lower(): a for a in repo_paths}
        self.paths = repo_paths
        self._called: dict[str, dict[str, set[str]]] = {}

    def repo_at(self, path: Path) -> str | None:
        target = _path_key(path)
        for root, alias in self.roots:  # deepest root first: a nested repo wins
            if target == root or target.startswith(root + os.sep):
                return alias
        return None

    def located(self, path: Path | None) -> tuple[str, str] | None:
        """``(repo, folder or file in it)`` of a path a config file names."""
        alias = self.repo_at(path) if path is not None else None
        if path is None or alias is None:
            return None
        return alias, _posix(Path(os.path.relpath(path, self.paths[alias])))

    def named(self, aliases: tuple[str, ...]) -> str | None:
        return next((self.aliases[a] for a in aliases if a in self.aliases), None)

    def service_of(self, repo: str, file: str) -> str:
        """The service of *repo* that *file* (relative to it) is in, ``""`` for the repo itself."""
        return self._services.get(repo, NO_SERVICES).service_of(file) or ""

    def service_at(self, path: Path | None) -> set[str | None]:
        """The service a folder is in: ``{""}`` for a repo that is one service, ``{None}``
        for a folder in no service.

        Empty when *path* does not say: the root of a repo of several services is where an
        image of any of them may be built.
        """
        found = self.located(path)
        if found is None:
            return set()
        repo, folder = found
        if service := self.service_of(repo, posixpath.join(folder, "_")):
            return {service}
        if folder:
            return {None}
        return set() if self._services.get(repo, NO_SERVICES).paths else {""}

    def called(self, repo: str, name: str) -> str | None:
        """The one service of *repo* called *name*: its folder or its package is that.

        A service around the others of that name (``cart`` and ``cart/src``) is the one.
        Ceiling: of two packages of one ecosystem that declare one name, the index keeps
        the first (``build_units/collect.py``), so the second goes by its folder here.
        """
        if (by_name := self._called.get(repo)) is None:
            by_name = self._called[repo] = defaultdict(set)
            services = self._services.get(repo, NO_SERVICES)
            for path in services.paths:
                by_name[_spelling(posixpath.basename(path))].add(path)
                by_name[_spelling(_own_name(services, path))].add(path)
        paths = by_name.get(_spelling(name), ())
        outer = min(paths, key=len, default=None)
        return outer if all(within(path, outer) for path in paths) else None


def _spelling(name: str) -> str:
    """*name* as a host spells it: ``Catalog.API`` is ``catalog-api``."""
    return name.lower().replace(".", "-").replace("_", "-")


def _only(values: Iterable[str | None]) -> str | None:
    """The one value of *values*, None when there are several or none."""
    seen = set(values)
    return next(iter(seen)) if len(seen) == 1 else None


def _settle(
    claimed: dict[tuple[str, str], dict[str, tuple[str, str]]],
    out: ServiceNameMap,
    services: dict[tuple[str, str, str], set[str | None]],
    paths: dict[tuple[str, str, str], set[str | None]] | None = None,
) -> None:
    for key, by_repo in claimed.items():
        if len(by_repo) == 1:
            [(repo, (source, evidence))] = by_repo.items()
            out.entries[key] = ServiceName(
                key[1],
                key[0],
                repo,
                source,
                evidence,
                value_path=_only((paths or {}).get((*key, repo), ())),
                service=_only(services.get((*key, repo), ())),
            )
        else:
            out.ambiguous[key] = tuple(sorted(by_repo))


@dataclass(frozen=True)
class _Spot:
    """The repo a name is placed in, and the service of it (None when not known)."""

    repo: str
    service: str | None = None


def _route_row(
    f: _Found, resolver: _Resolver, spot: Callable[[str, str, str | None], _Spot | None]
) -> GatewayRoute | None:
    """One route claim placed: its gateway and its target (repo ``""`` when unknown or itself)."""
    route: Route = f.claim.route  # type: ignore[assignment]
    if route.gateway:
        named = (spot(name, HOST, f.file_repo) for name in route.gateway)
        gateway = next((g for g in named if g is not None), None)
    elif f.file_repo is not None:
        own_path = f.evidence[len(f.file_repo) + 1 :]
        gateway = _Spot(f.file_repo, resolver.service_of(f.file_repo, own_path))
    else:
        gateway = None
    if gateway is None or not route.prefix:
        return None
    target = spot(f.claim.name, f.claim.kind, gateway.repo)
    if target is None or (
        target.repo == gateway.repo
        and (None in (target.service, gateway.service) or target.service == gateway.service)
    ):
        target = _Spot("")
    return GatewayRoute(
        gateway.repo,
        route.prefix,
        route.upstream,
        target.repo,
        f.claim.name,
        f.source.name,
        f.evidence,
        gateway_service=gateway.service,
        service=target.service,
    )


def _ways(rows: Iterable[GatewayRoute]) -> dict[tuple[str, str, str | None], GatewayRoute]:
    """The different ways *rows* forward one prefix: ``(repo, service, upstream)``.

    Services tell two targets apart only inside the gateway's own repo. In another repo a
    name that says no service and one that does are the same target.
    """
    ways: dict[tuple[str, str, str | None], GatewayRoute] = {}
    for row in rows:
        inside = (row.service or "") if row.repo == row.gateway else ""
        way = (row.repo, inside, row.upstream)
        kept = ways.setdefault(way, row)
        if kept.service != row.service:
            ways[way] = replace(kept, service=None)
    return ways


def _settle_routes(rows: Iterable[GatewayRoute]) -> tuple[GatewayRoute, ...]:
    """One route per gateway and prefix.

    A prefix sent two ways, to a service outside the workspace, or back to the
    gateway is kept as a blocker (no target, no rewrite) rather than dropped, so
    a shorter prefix of the same gateway cannot claim the paths under it.
    Blockers alone at a prefix dispute nothing (each forwards some paths under it,
    as ``/api/{version}/c/{all}`` and ``/api/{version}/b/{all}`` do), so each keeps
    its target and its edge. A route whose file does not say which service of the repo the
    gateway is adds nothing to the same route of one that is known.
    """
    by_key: dict[tuple[str, str, str], list[GatewayRoute]] = defaultdict(list)
    known: set[tuple[object, ...]] = set()
    unsaid: list[tuple[tuple[object, ...], GatewayRoute]] = []
    for row in rows:
        same = (row.gateway, row.prefix, row.name, row.upstream)
        if row.gateway_service is None:
            unsaid.append((same, row))
            continue
        known.add(same)
        by_key[(row.gateway, row.gateway_service, row.prefix)].append(row)
    for same, row in unsaid:
        if same not in known:
            by_key[(row.gateway, "", row.prefix)].append(row)
    settled: list[GatewayRoute] = []
    for (gateway, _, prefix), found in sorted(by_key.items(), key=lambda kv: kv[0]):
        ways = _ways(found)
        if all(upstream is None for *_, upstream in ways):
            settled.extend(ways.values())
            continue
        first = next(iter(ways.values()))
        if len(ways) > 1:
            targets = sorted({(repo, inside) for repo, inside, _ in ways})
            _log.debug("Gateway %s routes %s several ways: %s", gateway, prefix, targets)
            first = (
                replace(first, upstream=None, service=_only(r.service for r in ways.values()))
                if len(targets) == 1
                else replace(first, upstream=None, repo="", service=None)
            )
        settled.append(first)
    return tuple(settled)


def _deployed(
    resolver: _Resolver, source: str, w: Workload, file: str, repo: str | None
) -> DeployedWorkload:
    at, dockerfile = resolver.located(w.at), resolver.located(w.dockerfile)
    return DeployedWorkload(
        name=w.name,
        source=source,
        file=file,
        repo=repo,
        code_repo=at[0] if at else None,
        folder=at[1] if at else None,
        dockerfile=dockerfile[1] if at and dockerfile and dockerfile[0] == at[0] else None,
        image=w.image,
        command=w.command,
        schedule=w.schedule,
        once=w.once,
        ports=w.ports,
        host_ports=w.host_ports,
        hosts=w.hosts,
    )


def _listeners(
    names: Iterable[_Found], resolver: _Resolver
) -> dict[tuple[str | None, str], set[str | None]]:
    """The services that listen on each port, by repo and port, None for a program in no service."""
    out: dict[tuple[str | None, str], set[str | None]] = defaultdict(set)
    for f in names:
        if f.claim.kind == PORT and f.claim.at is not None:
            out[(f.file_repo, f.claim.name)] |= resolver.service_at(f.claim.at) or {None}
    return out


def build_service_name_map(
    repo_paths: dict[str, Path],
    workspace_root: Path | None = None,
    services_by_repo: Mapping[str, RepoServices] | None = None,
) -> ServiceNameMap:
    """Read every source in every repo (and the workspace root's files) into one map.

    With the services of each repo in *services_by_repo*, a name is also placed in one of
    them, which is what tells a gateway and its targets apart inside one repo.
    """
    reading = _Reading()
    for alias, root in repo_paths.items():
        _walk(alias, root, reading)
    if workspace_root is not None and workspace_root.resolve() not in {
        p.resolve() for p in repo_paths.values()
    }:
        _workspace_root_files(workspace_root, reading)

    base_found = [f for f in reading.names if f.claim.base_path is not None]
    found = [f for f in reading.names if f.claim.base_path is None and f.claim.kind != PORT]
    resolver = _Resolver(repo_paths, services_by_repo)
    out = ServiceNameMap(
        repos=frozenset(repo_paths),
        workloads=tuple(_deployed(resolver, *w) for w in reading.workloads),
        images=tuple(reading.images),
        unread=tuple(reading.unread),
    )
    claimed: dict[tuple[str, str], dict[str, tuple[str, str]]] = defaultdict(dict)
    at_service: dict[tuple[str, str, str], set[str | None]] = defaultdict(set)
    own: dict[tuple[str, str], set[str]] = defaultdict(set)
    deferred_own: list[tuple[_Found, str]] = []
    refs: list[_Found] = []
    routes: list[_Found] = []

    def claim(f: _Found, repo: str) -> None:
        claimed[(f.claim.kind, f.claim.name)].setdefault(repo, (f.source.name, f.evidence))
        at_service[(f.claim.kind, f.claim.name, repo)] |= resolver.service_at(f.claim.at)

    for f in found:
        c = f.claim
        if c.route is not None:
            routes.append(f)
            continue
        if c.ref is not None:
            refs.append(f)
            continue
        if c.own_repo and f.file_repo is not None:
            # Counted however the claim resolves: a manifest beside others is not sole.
            own[(f.source.name, f.file_repo)].add(c.name)
        repo = resolver.repo_at(c.at) if c.at is not None else None
        repo = repo or resolver.named(c.aliases)
        if repo is not None:
            claim(f, repo)
        elif c.own_repo and f.file_repo is not None:
            deferred_own.append((f, f.file_repo))
    for f, repo in deferred_own:
        if len(own[(f.source.name, repo)]) == 1:
            claim(f, repo)
    _settle(claimed, out, at_service)

    listeners = _listeners(reading.names, resolver)

    # An env key resolves through the finished host map, then the repo aliases.
    # Ceiling: keys and names are workspace-wide, not scoped to the stack that
    # declares them; two stacks reusing a name collide and are dropped. Scoping
    # by compose project is the upgrade if estates mix unrelated stacks.
    def spot(name: str, kind: str = HOST, home: str | None = None) -> _Spot | None:
        """Where *name* is: the map, then the repo aliases, then a service of the repo
        *home* that is called so. A name two files place in two spots has none, and so
        has a port two projects of *home* listen on."""
        if kind == LOCAL:
            service = _only(listeners.get((home, name), ()))
            return _Spot(home, service) if home and service is not None else None
        hit = out.lookup(name, kind)
        if hit is not None:
            service = hit.service
            if kind == HOST and hit.repo == home and not at_service.get((hit.kind, hit.name, home)):
                service = resolver.called(home, name)  # no file says which service it is
            return _Spot(hit.repo, service)
        if kind != HOST:
            return None  # an env key names no alias
        if repo := resolver.named((name.lower(),)):
            return _Spot(repo)
        if home is None or (kind, name.lower()) in out.ambiguous:
            return None
        service = resolver.called(home, name)
        return _Spot(home, service) if service is not None else None

    env_claimed: dict[tuple[str, str], dict[str, tuple[str, str]]] = defaultdict(dict)
    env_paths: dict[tuple[str, str, str], set[str | None]] = defaultdict(set)
    env_service: dict[tuple[str, str, str], set[str | None]] = defaultdict(set)
    for f in refs:
        found_at = spot(f.claim.ref or "")
        if found_at is not None:
            env_claimed[(ENV, f.claim.name)].setdefault(
                found_at.repo, (f.source.name, f.evidence)
            )
            env_paths[(ENV, f.claim.name, found_at.repo)].add(f.claim.value_path)
            env_service[(ENV, f.claim.name, found_at.repo)].add(found_at.service)
    _settle(env_claimed, out, env_service, env_paths)
    out.routed = bool(routes)
    rows = (_route_row(f, resolver, spot) for f in routes)
    out.routes = _settle_routes(row for row in rows if row is not None)

    if out.ambiguous:
        _log.debug("Service names left unmapped (claimed for several repos): %s", out.ambiguous)
    out.base_paths = _settle_base_paths(base_found, out, resolver, repo_paths)
    return out


def _module_of(hit: ServiceName) -> str | None:
    """The module whose own Spring config named *hit*, as a repo-relative directory.

    None when the name came from anywhere else (a compose or k8s file in a
    deploy repo): that does not say which module of the repo serves it.
    """
    if hit.source != spring.SOURCE.name:
        return None
    head = f"{hit.repo}/"
    if not hit.file.startswith(head):
        return None
    parts = hit.file[len(head) :].split("/")[:-1]
    if [p.lower() for p in parts[-1:]] == ["config"]:
        parts = parts[:-1]
    if [p.lower() for p in parts[-3:]] != ["src", "main", "resources"]:
        return None
    return "/".join(parts[:-3])


def _place_base_path(
    c: Claim, names: ServiceNameMap, resolver: _Resolver, repo_paths: dict[str, Path]
) -> tuple[str, str] | None:
    """``(repo, module)`` a base-path claim applies to, or None when unplaced."""
    if c.at is not None:
        repo = resolver.repo_at(c.at)
        if repo is None:
            return None
        module = Path(os.path.relpath(c.at, repo_paths[repo])).as_posix()
        return repo, "" if module == "." else module
    hit = names.lookup(c.name, HOST)
    module = _module_of(hit) if hit is not None else None
    if hit is not None and module is not None:
        return hit.repo, module
    repo = resolver.named((c.name,))
    return (repo, "") if repo is not None else None


def _settle_base_paths(
    found: list[_Found], names: ServiceNameMap, resolver: _Resolver, repo_paths: dict[str, Path]
) -> tuple[BasePath, ...]:
    """One base path per repo module; a module given two paths gets none.

    A module's own file places itself (``at``); a config server's file names a
    service, placed in the module whose own ``spring.application.name`` declared
    it or, failing that, in the repo whose alias it is (the whole repo). A name
    only a deploy file places says no module, so it places nothing.
    """
    paths: dict[tuple[str, str], dict[str, tuple[str, str]]] = defaultdict(dict)
    for f in found:
        placed = _place_base_path(f.claim, names, resolver, repo_paths)
        if placed is not None:
            paths[placed].setdefault(f.claim.base_path or "", (f.source.name, f.evidence))
    settled: list[BasePath] = []
    for (repo, module), by_path in sorted(paths.items()):
        if len(by_path) == 1:
            [(path, (source, evidence))] = by_path.items()
            settled.append(BasePath(repo, module, path, source, evidence))
        else:
            _log.debug("Base path of %s/%s read several ways: %s", repo, module, sorted(by_path))
    return tuple(settled)


__all__ = [
    "ENV",
    "HOST",
    "SOURCES",
    "BasePath",
    "BuiltImage",
    "DeployedWorkload",
    "GatewayRoute",
    "ServiceName",
    "ServiceNameMap",
    "build_service_name_map",
    "service_names_fingerprint",
    "services_fingerprint",
    "within",
]
