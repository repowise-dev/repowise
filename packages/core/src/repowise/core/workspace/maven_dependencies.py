"""Resolve local Maven coordinates into cross-repository package links."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from repowise.core.analysis.published_packages import maven_stands_alone
from repowise.core.ingestion.external_systems.maven_model import (
    MavenDependency,
    MavenModelDiagnostic,
    MavenProject,
    MavenReactor,
    load_maven_reactor,
)

_STRUCTURAL_SCOPES = frozenset({"compile", "runtime"})
#: The dependency types whose artifact hands its dependencies on, by the handlers of Maven 3.10.
_HANDS_ON_TYPES = frozenset(
    {"jar", "ejb", "ejb-client", "test-jar", "maven-plugin", "pom", "javadoc", "java-source"}
)


@dataclass(frozen=True)
class MavenWorkspaceLink:
    source_repo: str
    target_repo: str
    source_manifest: str
    target_manifest: str
    target_package: str
    requested_version: str | None
    scope: str
    resolution_basis: str = "unique_workspace_coordinate"


@dataclass(frozen=True)
class MavenWorkspaceDiagnostic:
    repo: str
    manifest: str
    code: str
    detail: str = ""


def _workspace_diagnostic(
    alias: str,
    diagnostic: MavenModelDiagnostic,
) -> MavenWorkspaceDiagnostic:
    return MavenWorkspaceDiagnostic(
        repo=alias,
        manifest=diagnostic.manifest,
        code=diagnostic.code,
        detail=diagnostic.detail,
    )


def _declared_reactor_projects(
    projects: tuple[MavenProject, ...],
    declared_manifests: tuple[str, ...],
) -> tuple[MavenProject, ...]:
    """Prefer the root reactor over unrelated nested example/fixture POMs."""
    if "pom.xml" in declared_manifests:
        by_manifest = {project.manifest: project for project in projects}
        return tuple(
            project
            for manifest in declared_manifests
            if (project := by_manifest.get(manifest)) is not None
        )

    by_manifest = {project.manifest: project for project in projects}
    root = by_manifest.get("pom.xml")
    if root is None:
        return projects

    selected: list[MavenProject] = []
    pending = [root.manifest]
    seen: set[str] = set()
    while pending:
        manifest = pending.pop(0)
        if manifest in seen:
            continue
        seen.add(manifest)
        project = by_manifest.get(manifest)
        if project is None:
            continue
        selected.append(project)
        pending.extend(project.modules)
    return tuple(selected)


def _inherited_by_dependents(dependency: MavenDependency) -> bool:
    """Whether *dependency* is compile or runtime, not optional, and resolved."""
    return not (
        dependency.optional
        or dependency.has_unresolved_structural_metadata
        or dependency.scope not in _STRUCTURAL_SCOPES
        or not _named(dependency)
    )


def _structural(dependency: MavenDependency) -> bool:
    """Whether *dependency* is inherited by dependents and its type is not ``pom``."""
    return _inherited_by_dependents(dependency) and dependency.dependency_type != "pom"


def _named(item: MavenDependency | MavenProject) -> bool:
    """Whether the coordinate of *item* is resolved."""
    return not (item.has_unresolved_coordinate or not item.group_id or not item.artifact_id)


@dataclass(frozen=True)
class _Workspace:
    projects: dict[str, tuple[MavenProject, ...]]
    producers: dict[str, list[tuple[str, MavenProject]]]
    diagnostics: list[MavenWorkspaceDiagnostic]


def _selected_diagnostics(
    alias: str, reactor: MavenReactor, projects: tuple[MavenProject, ...]
) -> list[MavenWorkspaceDiagnostic]:
    has_root_reactor = "pom.xml" in reactor.declared_manifests
    selected_manifests = (
        set(reactor.declared_manifests)
        if has_root_reactor
        else {project.manifest for project in projects}
    )
    return [
        _workspace_diagnostic(alias, item)
        for item in reactor.diagnostics
        if not has_root_reactor or item.manifest in selected_manifests
    ]


def _load(repo_paths: dict[str, Path], poms_by_repo: dict[str, list[Path]]) -> _Workspace:
    projects_by_repo: dict[str, tuple[MavenProject, ...]] = {}
    diagnostics: list[MavenWorkspaceDiagnostic] = []
    producers: dict[str, list[tuple[str, MavenProject]]] = defaultdict(list)

    for alias in sorted(repo_paths):
        reactor = load_maven_reactor(
            repo_paths[alias],
            tuple(sorted(poms_by_repo.get(alias, []))),
        )
        projects_by_repo[alias] = _declared_reactor_projects(
            reactor.projects, reactor.declared_manifests
        )
        diagnostics.extend(_selected_diagnostics(alias, reactor, projects_by_repo[alias]))
        for project in projects_by_repo[alias]:
            if _named(project):
                producers[project.coordinate].append((alias, project))
    return _Workspace(projects_by_repo, producers, diagnostics)


def detect_maven_dependencies(
    repo_paths: dict[str, Path],
    poms_by_repo: dict[str, list[Path]],
) -> tuple[list[MavenWorkspaceLink], list[MavenWorkspaceDiagnostic]]:
    """Return exact local Maven links and honest non-match diagnostics.

    ``poms_by_repo`` must come from the caller's bounded workspace scan.  Duplicate
    producers outside the reactor of the declaring repo do not create an edge.
    """
    workspace = _load(repo_paths, poms_by_repo)
    projects_by_repo, producers = workspace.projects, workspace.producers
    diagnostics = workspace.diagnostics
    links: list[MavenWorkspaceLink] = []
    for source_alias in sorted(projects_by_repo):
        for source_project in projects_by_repo[source_alias]:
            for dependency in source_project.dependencies:
                if not _structural(dependency):
                    continue

                matches = producers.get(dependency.coordinate, [])
                if not matches:
                    diagnostics.append(
                        MavenWorkspaceDiagnostic(
                            repo=source_alias,
                            manifest=source_project.manifest,
                            code="external_coordinate",
                            detail=dependency.coordinate,
                        )
                    )
                    continue
                target = _resolve_producer(workspace, source_alias, dependency)
                if target is None:
                    locations = ",".join(
                        f"{alias}:{project.manifest}" for alias, project in matches
                    )
                    diagnostics.append(
                        MavenWorkspaceDiagnostic(
                            repo=source_alias,
                            manifest=source_project.manifest,
                            code="ambiguous_coordinate",
                            detail=f"{dependency.coordinate} -> {locations}",
                        )
                    )
                    continue

                target_alias, target_project = target
                if target_alias == source_alias:
                    continue
                links.append(
                    MavenWorkspaceLink(
                        source_repo=source_alias,
                        target_repo=target_alias,
                        source_manifest=source_project.manifest,
                        target_manifest=target_project.manifest,
                        target_package=dependency.coordinate,
                        requested_version=dependency.version,
                        scope=dependency.scope,
                    )
                )

    return links, list(dict.fromkeys(diagnostics))


def _hands_on(dependency: MavenDependency) -> bool:
    """Whether Maven hands the dependencies of the artifact *dependency* names on."""
    return dependency.dependency_type in _HANDS_ON_TYPES


def _resolve_producer(
    workspace: _Workspace, source_alias: str, dependency: MavenDependency
) -> tuple[str, MavenProject] | None:
    """The project *dependency* names: one of the declaring repo, else the only producer."""
    if not _named(dependency):
        return None
    matches = workspace.producers.get(dependency.coordinate, [])
    own = [match for match in matches if match[0] == source_alias]
    candidates = own or matches
    return candidates[0] if len(candidates) == 1 else None


def module_dependencies(
    repo_paths: dict[str, Path],
    poms_by_repo: dict[str, list[Path]],
    repos: Collection[str],
) -> dict[str, dict[str, frozenset[str]]]:
    """``{repo: {manifest of a module: the coordinates of the modules it depends on}}``.

    Limit: an artifact of a type that no handler gives (:func:`_hands_on`) hands nothing
    on here, so a module may lack one it depends on.
    """
    workspace = _load(repo_paths, poms_by_repo)
    return {
        alias: {
            project.manifest: frozenset(
                module.coordinate
                for module in _received(
                    workspace, ((alias, d) for d in project.dependencies if _first_hop(d))
                ).values()
            )
            for project in workspace.projects.get(alias, ())
        }
        for alias in repos
    }


def _first_hop(dependency: MavenDependency) -> bool:
    """Whether *dependency* names a module its declaring module is built against."""
    return dependency.scope != "system"


def _received(
    workspace: _Workspace,
    edges: Iterable[tuple[str, MavenDependency]],
    stops: Callable[[str, MavenProject], bool] = lambda alias, module: False,
) -> dict[tuple[str, str], MavenProject]:
    """The modules named by *edges* (repo of the pom, dependency) and those handed on from them."""
    reached: dict[tuple[str, str], MavenProject] = {}
    walked: set[tuple[str, str]] = set()
    queue = list(edges)
    while queue:
        source, dependency = queue.pop()
        target = _resolve_producer(workspace, source, dependency)
        if target is None:
            continue
        alias, module = target
        key = (alias, module.manifest)
        reached[key] = module
        if key in walked or not _hands_on(dependency):
            continue
        walked.add(key)
        if not stops(alias, module):
            queue.extend((alias, d) for d in module.dependencies if _inherited_by_dependents(d))
    return reached


def _stands_alone(repo_root: Path, project: MavenProject) -> bool:
    """Whether *project* stands alone (:func:`.maven_stands_alone`)."""
    try:
        text = (repo_root / project.manifest).read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    return maven_stands_alone(project.packaging, text)


def depended_dirs(
    repo_paths: dict[str, Path], poms_by_repo: dict[str, list[Path]]
) -> dict[str, frozenset[str]]:
    """The dirs of the modules a pom of another repo depends on, and what they need.

    Limits. Missed, never wrong: the needs of a module that stands alone (:func:`_stands_alone`),
    also where the edge names an artifact of it that hands them on (a ``test-jar``, a ``classes``
    jar, the plain jar of a Boot module); a module that names the Boot plugin only in
    ``pluginManagement``, a profile or a property. A war whose packaging a property holds, and a
    jar whose pom names a war in a plugin first, differ from :func:`jvm_published`.
    """
    if len(repo_paths) < 2:
        return {}
    workspace = _load(repo_paths, poms_by_repo)
    first_hops = (
        (source, dependency)
        for source, dependency, (target, _) in _resolved_dependencies(workspace)
        if target != source and _first_hop(dependency)
    )
    reached: dict[str, set[str]] = defaultdict(set)
    for alias, manifest in _received(
        workspace, first_hops, lambda alias, module: _stands_alone(repo_paths[alias], module)
    ):
        parent = PurePosixPath(manifest).parent.as_posix()
        reached[alias].add("" if parent == "." else parent)
    return {alias: frozenset(dirs) for alias, dirs in reached.items()}


def _resolved_dependencies(
    workspace: _Workspace,
) -> Iterator[tuple[str, MavenDependency, tuple[str, MavenProject]]]:
    """Each dependency that names one module (:func:`_resolve_producer`), with the module."""
    for source_alias, projects in workspace.projects.items():
        for dependency in (d for project in projects for d in project.dependencies):
            target = _resolve_producer(workspace, source_alias, dependency)
            if target is not None:
                yield source_alias, dependency, target
