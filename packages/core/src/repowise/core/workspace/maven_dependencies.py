"""Resolve local Maven coordinates into cross-repository package links.

Also the projects that the build of another repository fetches, walked as Maven
walks them. Ceilings: a dependency or exclusion in a profile is not read, the
walk does not pass through an artifact no repository of the workspace builds,
the dependency management of the dependent is not applied to what is handed
on, and a coordinate that two repositories build is fetched from neither. Where
one coordinate is declared twice, two types that Maven stores in one file
(``ejb`` and ``jar``, ``test-jar`` and the classifier ``tests``) count as two
declarations, and of two at one depth the parent pom's comes first, where Maven
puts the module's own first. In a repo with no root pom, a pom in test or
example material is no project, also one that is a build of its own, such as
``integration-tests/pom.xml``.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from repowise.core.ingestion.external_systems.maven_model import (
    MavenDependency,
    MavenModelDiagnostic,
    MavenProject,
    load_maven_reactor,
)
from repowise.core.support_paths import is_test_or_example_path

_STRUCTURAL_SCOPES = frozenset({"compile", "runtime"})
#: Types whose artifact holds its own dependencies, so Maven hands none of them
#: on (``includesDependencies`` of the artifact handlers of ``maven-core``).
_SELF_CONTAINED_TYPES = frozenset({"war", "ear", "rar", "fatjar"})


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
        return tuple(p for p in projects if not is_test_or_example_path(p.manifest))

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


def _producers(
    projects_by_repo: Mapping[str, Sequence[MavenProject]],
) -> dict[str, list[tuple[str, MavenProject]]]:
    producers: dict[str, list[tuple[str, MavenProject]]] = defaultdict(list)
    for alias in sorted(projects_by_repo):
        for project in projects_by_repo[alias]:
            if project.has_unresolved_coordinate or not project.group_id or not project.artifact_id:
                continue
            producers[project.coordinate].append((alias, project))
    return producers


def _excluded(dependency: MavenDependency, exclusions: frozenset[str]) -> bool:
    return any(
        group in ("*", dependency.group_id) and artifact in ("*", dependency.artifact_id)
        for group, _, artifact in (e.partition(":") for e in exclusions)
    )


def fetched_manifests(
    projects_by_repo: Mapping[str, Sequence[MavenProject]],
) -> dict[str, set[str]]:
    """The manifests of each repo's projects that the build of another repo fetches.

    Pass the declared reactor projects of every repo.
    """
    producers = _producers(projects_by_repo)
    fetched: dict[str, set[str]] = defaultdict(set)
    for alias in sorted(projects_by_repo):
        for root in projects_by_repo[alias]:
            for target_alias, manifest in _fetched_by(alias, root, producers):
                fetched[target_alias].add(manifest)
    return fetched


def _fetched_by(
    alias: str, root: MavenProject, producers: Mapping[str, list[tuple[str, MavenProject]]]
) -> Iterator[tuple[str, str]]:
    # Breadth first, so the nearest declaration of a coordinate comes first:
    # Maven keeps that one and drops what the others hand on.
    pending: deque[tuple[MavenDependency, frozenset[str]]] = deque(
        (dependency, frozenset())
        for dependency in root.dependencies
        if dependency.scope != "system"
    )
    met: set[tuple[str, str, str]] = set()
    while pending:
        dependency, exclusions = pending.popleft()
        key = (dependency.coordinate, dependency.dependency_type, dependency.classifier)
        if key in met:
            continue
        met.add(key)
        matches = producers.get(dependency.coordinate, [])
        if dependency.has_unresolved_structural_metadata or len(matches) != 1:
            continue
        target_alias, project = matches[0]
        if target_alias == alias:
            continue
        if dependency.dependency_type != "pom":
            yield target_alias, project.manifest
        pending.extend(_handed_on(dependency, project, exclusions))


def _handed_on(
    dependency: MavenDependency, project: MavenProject, exclusions: frozenset[str]
) -> list[tuple[MavenDependency, frozenset[str]]]:
    # An exclusion left open by a property could name any dependency below.
    if dependency.dependency_type in _SELF_CONTAINED_TYPES or any(
        "${" in e for e in dependency.exclusions
    ):
        return []
    exclusions |= frozenset(dependency.exclusions)
    return [
        (below, exclusions)
        for below in project.dependencies
        if below.scope in _STRUCTURAL_SCOPES
        and not below.optional
        and not _excluded(below, exclusions)
    ]


def detect_maven_dependencies(
    repo_paths: dict[str, Path],
    poms_by_repo: dict[str, list[Path]],
) -> tuple[list[MavenWorkspaceLink], list[MavenWorkspaceDiagnostic]]:
    """Return exact local Maven links and honest non-match diagnostics.

    ``poms_by_repo`` must come from the caller's bounded workspace scan.  A
    dependency matches only one effective project coordinate across the
    entire selected workspace; duplicate producers are ambiguous and do not
    create an edge.
    """

    projects_by_repo: dict[str, tuple[MavenProject, ...]] = {}
    diagnostics: list[MavenWorkspaceDiagnostic] = []

    for alias in sorted(repo_paths):
        reactor = load_maven_reactor(
            repo_paths[alias],
            tuple(sorted(poms_by_repo.get(alias, []))),
        )
        projects_by_repo[alias] = _declared_reactor_projects(
            reactor.projects, reactor.declared_manifests
        )
        has_root_reactor = "pom.xml" in reactor.declared_manifests
        selected_manifests = (
            set(reactor.declared_manifests)
            if has_root_reactor
            else {project.manifest for project in projects_by_repo[alias]}
        )
        diagnostics.extend(
            _workspace_diagnostic(alias, item)
            for item in reactor.diagnostics
            if not has_root_reactor or item.manifest in selected_manifests
        )

    producers = _producers(projects_by_repo)
    links: list[MavenWorkspaceLink] = []
    for source_alias in sorted(projects_by_repo):
        for source_project in projects_by_repo[source_alias]:
            for dependency in source_project.dependencies:
                if (
                    dependency.optional
                    or dependency.has_unresolved_structural_metadata
                    or dependency.scope not in _STRUCTURAL_SCOPES
                    or dependency.dependency_type == "pom"
                    or dependency.has_unresolved_coordinate
                    or not dependency.group_id
                    or not dependency.artifact_id
                ):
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
                if len(matches) != 1:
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

                target_alias, target_project = matches[0]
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
