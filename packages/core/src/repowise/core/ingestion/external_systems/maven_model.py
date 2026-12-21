"""Bounded, filesystem-only Maven POM model resolution.

This module deliberately implements a small Maven subset.  It reads POM XML
already present in a repository and resolves local parents, reactor modules,
properties, and dependency-management entries.  It never invokes Maven,
loads settings, downloads artifacts, or attempts transitive resolution.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from repowise.core.fsutils import repo_relative
from repowise.core.ingestion.declared_versions import DeclaredVersion
from repowise.core.ingestion.xml_lines import parse_with_lines

_NS = re.compile(r"\{[^}]*\}")
_PROP_RE = re.compile(r"\$\{([^}]+)\}")
_MAX_PARENT_DEPTH = 16
_MAX_PROPERTY_PASSES = 8
_WHOLE_PROP_RE = re.compile(r"\$\{([^}]+)\}")

# Where a POM sets the Java language level, strongest first: the compiler
# plugin's ``<release>``, then the matching ``maven.compiler.*`` property, then
# ``target`` and ``source``, then ``java.version``, which only a Spring Boot
# parent feeds to the compiler on its own (elsewhere it counts through a
# ``${java.version}`` reference in one of the settings above).
_JAVA_LEVEL_SOURCES = (
    ("compiler", "release"),
    ("property", "maven.compiler.release"),
    ("compiler", "target"),
    ("property", "maven.compiler.target"),
    ("compiler", "source"),
    ("property", "maven.compiler.source"),
    ("property", "java.version"),
)
_SPRING_BOOT_GROUP = "org.springframework.boot"
_SPRING_BOOT_PARENTS = frozenset(
    {"spring-boot-starter-parent", "spring-boot-parent", "spring-boot-dependencies"}
)
# (framework id, groupId, BOM artifactId, artifactIds whose own pinned version counts)
_FRAMEWORK_BOMS = (
    ("spring-boot", _SPRING_BOOT_GROUP, "spring-boot-dependencies", ()),
    (
        "spring-framework",
        "org.springframework",
        "spring-framework-bom",
        ("spring-core", "spring-context"),
    ),
)

DEPLOY_PLUGIN = "maven-deploy-plugin"
DEPLOY_SKIP_PROPERTY = "maven.deploy.skip"
# Plugins that upload a module in place of maven-deploy-plugin, which such a build often skips.
UPLOAD_PLUGINS = frozenset({"central-publishing-maven-plugin", "nexus-staging-maven-plugin"})


@dataclass(frozen=True)
class MavenDependency:
    group_id: str
    artifact_id: str
    version: str | None
    scope: str
    optional: bool
    dependency_type: str
    classifier: str
    declared_in: str
    has_unresolved_structural_metadata: bool = False
    #: ``groupId:artifactId`` of each dependency Maven leaves out below this one,
    #: ``*`` for any group or artifact, with those of its dependency-management entry.
    exclusions: tuple[str, ...] = ()

    @property
    def coordinate(self) -> str:
        return f"{self.group_id}:{self.artifact_id}"

    @property
    def has_unresolved_coordinate(self) -> bool:
        return "${" in self.group_id or "${" in self.artifact_id


@dataclass(frozen=True)
class MavenProject:
    group_id: str
    artifact_id: str
    version: str | None
    packaging: str
    manifest: str
    modules: tuple[str, ...]
    #: The parent's dependencies first, where Maven's effective POM puts the module's own first.
    dependencies: tuple[MavenDependency, ...]
    #: The Java language level the effective POM declares (``java``), or None.
    java: DeclaredVersion | None = None
    #: ``spring-boot`` and ``spring-framework`` versions the effective POM declares.
    frameworks: tuple[DeclaredVersion, ...] = ()
    #: ``groupId:artifactId`` of every plugin this POM itself configures and of
    #: what those plugins load. Not inherited: the POM that writes one uses it.
    build_tools: tuple[str, ...] = ()
    #: Whether the effective POM turns ``maven-deploy-plugin`` off and nothing read here leaves that open.
    skips_deploy: bool = False

    @property
    def coordinate(self) -> str:
        return f"{self.group_id}:{self.artifact_id}"

    @property
    def has_unresolved_coordinate(self) -> bool:
        return "${" in self.group_id or "${" in self.artifact_id


@dataclass(frozen=True)
class MavenModelDiagnostic:
    manifest: str
    code: str
    detail: str = ""


@dataclass(frozen=True)
class MavenReactor:
    projects: tuple[MavenProject, ...] = ()
    diagnostics: tuple[MavenModelDiagnostic, ...] = ()
    declared_manifests: tuple[str, ...] = ()


@dataclass
class _RawDependency:
    group_id: str
    artifact_id: str
    version: str
    scope: str
    optional: str
    dependency_type: str
    classifier: str
    #: Line of the ``<version>``, else of the ``<dependency>``.
    line: int = 0
    exclusions: list[tuple[str, str]] = field(default_factory=list)


@dataclass(frozen=True)
class _ExternalParent:
    """A parent POM this model does not read: its coordinates and where they are declared."""

    group_id: str
    artifact_id: str
    version: str
    file: str
    line: int

    @property
    def gav(self) -> str:
        return f"{self.group_id}:{self.artifact_id}:{self.version}"


@dataclass
class _DeploySkip:
    #: ``plugins`` and ``pluginManagement`` to (``<skip>``, whether child POMs inherit it).
    values: dict[str, tuple[str, bool]] = field(default_factory=dict)
    #: Properties a profile sets, or a POM leaves empty.
    open_properties: set[str] = field(default_factory=set)
    #: A POM holds an upload plugin, or a setting of the deploy plugin that can undo the skip.
    is_open: bool = False


@dataclass
class _RawPom:
    path: Path
    relative_path: str
    group_id: str
    artifact_id: str
    version: str
    packaging: str
    parent_group_id: str
    parent_artifact_id: str
    parent_version: str
    parent_path: Path | None
    external_parent_detail: str
    properties: dict[str, str] = field(default_factory=dict)
    managed: list[_RawDependency] = field(default_factory=list)
    dependencies: list[_RawDependency] = field(default_factory=list)
    modules: list[str] = field(default_factory=list)
    parent_line: int = 0
    property_lines: dict[str, int] = field(default_factory=dict)
    #: ``maven-compiler-plugin`` ``release``/``target``/``source`` to (value, line).
    compiler: dict[str, tuple[str, int]] = field(default_factory=dict)
    #: (groupId, artifactId) of each configured plugin and its own dependencies.
    build_tools: list[tuple[str, str]] = field(default_factory=list)
    deploy: _DeploySkip = field(default_factory=_DeploySkip)


@dataclass
class _EffectivePom:
    project: MavenProject
    properties: dict[str, str]
    raw_properties: dict[str, str]
    managed_entries: tuple[tuple[_RawDependency, str], ...]
    dependency_entries: tuple[tuple[_RawDependency, str], ...]
    #: Property name to the (file, line) of the definition that wins.
    property_origins: dict[str, tuple[str, int]] = field(default_factory=dict)
    #: Compiler setting to (value, file, line), the child's over its parents'.
    compiler: dict[str, tuple[str, str, int]] = field(default_factory=dict)
    external_parent: _ExternalParent | None = None
    deploy: _DeploySkip = field(default_factory=_DeploySkip)


def _strip_ns(tag: str) -> str:
    return _NS.sub("", tag)


def _find(element: ET.Element, local_name: str) -> ET.Element | None:
    return next(
        (child for child in element if _strip_ns(child.tag) == local_name),
        None,
    )


def _find_text(element: ET.Element, local_name: str) -> str:
    child = _find(element, local_name)
    return (child.text or "").strip() if child is not None else ""


def _dependencies(element: ET.Element | None, lines: dict[ET.Element, int]) -> list[_RawDependency]:
    if element is None:
        return []
    dependencies = _find(element, "dependencies")
    if dependencies is None:
        return []
    result: list[_RawDependency] = []
    for dependency in dependencies:
        if _strip_ns(dependency.tag) != "dependency":
            continue
        version = _find(dependency, "version")
        exclusions = _find(dependency, "exclusions")
        result.append(
            _RawDependency(
                group_id=_find_text(dependency, "groupId"),
                artifact_id=_find_text(dependency, "artifactId"),
                version=_find_text(dependency, "version"),
                scope=_find_text(dependency, "scope"),
                optional=_find_text(dependency, "optional"),
                dependency_type=_find_text(dependency, "type"),
                classifier=_find_text(dependency, "classifier"),
                line=lines.get(version if version is not None else dependency, 0),
                exclusions=[
                    (_find_text(exclusion, "groupId"), _find_text(exclusion, "artifactId"))
                    for exclusion in (exclusions if exclusions is not None else ())
                ],
            )
        )
    return result


def _build_tools(root: ET.Element) -> list[tuple[str, str]]:
    """(groupId, artifactId) of every ``<plugin>`` this POM runs and of what each loads.

    Read wherever the POM configures one: ``<build>``, ``<reporting>`` or a
    ``<profile>``. Maven builds such a module of the reactor first, as it does
    a dependency. A plugin only ``<pluginManagement>`` names runs nowhere by
    that, but its ``<dependencies>`` load wherever a module applies it.
    """
    tools: list[tuple[str, str]] = []
    managed = {
        plugin
        for element in root.iter()
        if _strip_ns(element.tag) == "pluginManagement"
        for plugin in element.iter()
    }
    for plugin in root.iter():
        if _strip_ns(plugin.tag) != "plugin":
            continue
        if plugin not in managed:
            tools.append((_find_text(plugin, "groupId"), _find_text(plugin, "artifactId")))
        tools.extend((dep.group_id, dep.artifact_id) for dep in _dependencies(plugin, {}))
    return tools


def _compiler_settings(
    root: ET.Element, lines: dict[ET.Element, int]
) -> dict[str, tuple[str, int]]:
    """The ``maven-compiler-plugin`` ``release``, ``target`` and ``source`` this POM writes, with lines.

    ``<build><plugins>`` wins over ``<build><pluginManagement>`` in the same POM.
    """
    settings: dict[str, tuple[str, int]] = {}
    for _holder, plugin in _build_plugins(root):
        if _find_text(plugin, "artifactId") == "maven-compiler-plugin":
            settings.update(_compiler_configuration(plugin, lines))
    return settings


def _children(element: ET.Element | None, local_name: str) -> list[ET.Element]:
    child = _find(element, local_name) if element is not None else None
    return list(child) if child is not None else []


def _build_plugins(element: ET.Element) -> Iterator[tuple[str, ET.Element]]:
    """Each plugin of a POM or a profile with its holder, ``pluginManagement`` first."""
    build = _find(element, "build")
    management = _find(build, "pluginManagement") if build is not None else None
    for name, holder in (("pluginManagement", management), ("plugins", build)):
        for plugin in _children(holder, "plugins"):
            yield name, plugin


def _deploy_skip(root: ET.Element) -> _DeploySkip:
    deploy = _DeploySkip()
    for holder, plugin in _build_plugins(root):
        artifact = _find_text(plugin, "artifactId")
        if artifact in UPLOAD_PLUGINS:
            deploy.is_open = True
        elif artifact == DEPLOY_PLUGIN:
            configuration = _find(plugin, "configuration")
            value = _find_text(configuration, "skip") if configuration is not None else ""
            inherited = _find(plugin, "inherited")
            passes = inherited is None or (inherited.text or "").strip().lower() == "true"
            deploy.values[holder] = (value, passes)
            # An attribute is combine.self or combine.children, which can drop a parent's skip.
            combined = any(element.attrib for element in plugin.iter())
            deploy.is_open |= combined or _find(plugin, "executions") is not None
    empty = (p for p in _children(root, "properties") if not (p.text or "").strip())
    deploy.open_properties.update(_strip_ns(p.tag) for p in empty)
    for profile in _children(root, "profiles"):
        artifacts = {_find_text(plugin, "artifactId") for _, plugin in _build_plugins(profile)}
        deploy.is_open |= not artifacts.isdisjoint({DEPLOY_PLUGIN, *UPLOAD_PLUGINS})
        deploy.open_properties.update(_strip_ns(p.tag) for p in _children(profile, "properties"))
    return deploy


def _inherited_deploy_skip(parent: _EffectivePom | None, raw: _RawPom) -> _DeploySkip:
    if parent is None:
        return raw.deploy
    values = {holder: entry for holder, entry in parent.deploy.values.items() if entry[1]}
    for holder, (value, inherited) in raw.deploy.values.items():
        values[holder] = (value or values.get(holder, ("", True))[0], inherited)
    return _DeploySkip(
        values,
        parent.deploy.open_properties | raw.deploy.open_properties,
        parent.deploy.is_open or raw.deploy.is_open,
    )


def _skips_deploy(deploy: _DeploySkip, raw_properties: dict[str, str]) -> bool:
    if deploy.is_open:
        return False
    # Maven adds pluginManagement after inheritance, so a parent's plugins win over it.
    configured = (deploy.values.get(holder, ("",))[0] for holder in ("plugins", "pluginManagement"))
    value = next(filter(None, configured), "${" + DEPLOY_SKIP_PROPERTY + "}")
    settled = {k: v for k, v in raw_properties.items() if k not in deploy.open_properties}
    return _resolve(value, settled).lower() == "true"


def _compiler_configuration(
    plugin: ET.Element, lines: dict[ET.Element, int]
) -> dict[str, tuple[str, int]]:
    """The non-empty ``release``, ``target`` and ``source`` of one compiler plugin's configuration."""
    configuration = _find(plugin, "configuration")
    if configuration is None:
        return {}
    settings: dict[str, tuple[str, int]] = {}
    for key in ("release", "target", "source"):
        element = _find(configuration, key)
        if element is not None and (text := (element.text or "").strip()):
            settings[key] = (text, lines.get(element, 0))
    return settings


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _parse_raw(
    manifest_path: Path,
    repo_root: Path,
    diagnostics: list[MavenModelDiagnostic],
) -> _RawPom | None:
    try:
        root, lines = parse_with_lines(manifest_path)
    except (ET.ParseError, OSError) as exc:
        diagnostics.append(
            MavenModelDiagnostic(
                manifest=_relative(manifest_path, repo_root),
                code="malformed_pom",
                detail=type(exc).__name__,
            )
        )
        return None

    parent = _find(root, "parent")
    parent_path: Path | None = None
    external_parent_detail = ""
    parent_group_id = parent_artifact_id = parent_version = ""
    parent_line = 0
    if parent is not None:
        parent_group_id = _find_text(parent, "groupId")
        parent_artifact_id = _find_text(parent, "artifactId")
        parent_version = _find_text(parent, "version")
        version_element = _find(parent, "version")
        parent_line = lines.get(version_element if version_element is not None else parent, 0)
        relative = _find(parent, "relativePath")
        # Maven defaults to ../pom.xml.  An explicitly empty element disables
        # local parent lookup and leaves the parent external to this model.
        if relative is None:
            relative_text: str | None = "../pom.xml"
        else:
            relative_text = (relative.text or "").strip() or None
        if relative_text is not None:
            candidate = (manifest_path.parent / relative_text).resolve()
            if candidate.is_dir():
                candidate /= "pom.xml"
            root_resolved = repo_root.resolve()
            if _is_within(candidate, root_resolved):
                parent_path = candidate
            else:
                external_parent_detail = (
                    f"{parent_group_id}:{parent_artifact_id}:{parent_version} "
                    f"(outside repository: {relative_text})"
                )
        else:
            external_parent_detail = (
                f"{parent_group_id}:{parent_artifact_id}:{parent_version} (local lookup disabled)"
            )

    properties: dict[str, str] = {}
    property_lines: dict[str, int] = {}
    props = _find(root, "properties")
    if props is not None:
        for child in props:
            if child.text is not None:
                properties[_strip_ns(child.tag)] = child.text.strip()
                property_lines[_strip_ns(child.tag)] = lines.get(child, 0)

    modules: list[str] = []
    modules_element = _find(root, "modules")
    if modules_element is not None:
        modules = [
            (module.text or "").strip()
            for module in modules_element
            if _strip_ns(module.tag) == "module" and (module.text or "").strip()
        ]

    return _RawPom(
        path=manifest_path.resolve(),
        relative_path=_relative(manifest_path, repo_root),
        group_id=_find_text(root, "groupId"),
        artifact_id=_find_text(root, "artifactId"),
        version=_find_text(root, "version"),
        packaging=_find_text(root, "packaging") or "jar",
        parent_group_id=parent_group_id,
        parent_artifact_id=parent_artifact_id,
        parent_version=parent_version,
        parent_path=parent_path,
        external_parent_detail=external_parent_detail,
        properties=properties,
        managed=_dependencies(_find(root, "dependencyManagement"), lines),
        dependencies=_dependencies(root, lines),
        modules=modules,
        parent_line=parent_line,
        property_lines=property_lines,
        compiler=_compiler_settings(root, lines),
        build_tools=_build_tools(root),
        deploy=_deploy_skip(root),
    )


def _relative(path: Path, repo_root: Path) -> str:
    return repo_relative(path, repo_root, resolve=True) or path.name


def _resolve(value: str, properties: dict[str, str]) -> str:
    current = value
    for _ in range(_MAX_PROPERTY_PASSES):
        resolved = _PROP_RE.sub(
            lambda match: properties.get(match.group(1), match.group(0)), current
        )
        if resolved == current:
            break
        current = resolved
    return current


def _resolve_properties(properties: dict[str, str]) -> dict[str, str]:
    resolved = dict(properties)
    for _ in range(_MAX_PROPERTY_PASSES):
        changed = False
        for key, value in tuple(resolved.items()):
            new_value = _resolve(value, resolved)
            if new_value != value:
                resolved[key] = new_value
                changed = True
        if not changed:
            break
    return resolved


def _exclusions(dependency: _RawDependency, properties: dict[str, str]) -> tuple[str, ...]:
    return tuple(
        f"{_resolve(group, properties)}:{_resolve(artifact, properties)}"
        for group, artifact in dependency.exclusions
    )


def _manage_scope(
    scopes: dict[tuple[str, str, str, str], str], key: tuple[str, str, str, str], scope: str
) -> None:
    """Set the dependencyManagement scope of *key*; remove it where the entry has no usable one."""
    scope = scope.strip().lower()
    if scope and scope != "import" and "${" not in scope:
        scopes[key] = scope
    else:
        scopes.pop(key, None)


def _inherited_origins(
    parent: _EffectivePom | None, raw: _RawPom
) -> tuple[dict[str, tuple[str, int]], dict[str, tuple[str, str, int]]]:
    """Where each property and compiler setting is defined: *raw* over its local parents."""
    origins = dict(parent.property_origins) if parent is not None else {}
    origins.update(
        (name, (raw.relative_path, raw.property_lines.get(name, 0))) for name in raw.properties
    )
    compiler = dict(parent.compiler) if parent is not None else {}
    compiler.update(
        (key, (value, raw.relative_path, line)) for key, (value, line) in raw.compiler.items()
    )
    return origins, compiler


@dataclass(frozen=True)
class _FactScope:
    """What a declared version is read against in one effective POM."""

    properties: dict[str, str]
    raw_properties: dict[str, str]
    origins: dict[str, tuple[str, int]]
    external_parent: _ExternalParent | None


def _external_parent(parent: _EffectivePom | None, raw: _RawPom) -> _ExternalParent | None:
    """The nearest parent this model does not read: the local parent's, else *raw*'s own."""
    if parent is not None:
        return parent.external_parent
    if not raw.parent_artifact_id:
        return None
    return _ExternalParent(
        raw.parent_group_id,
        raw.parent_artifact_id,
        raw.parent_version,
        raw.relative_path,
        raw.parent_line,
    )


def _declared(
    fact_id: str, value: str, file: str, line: int, scope: _FactScope
) -> DeclaredVersion | None:
    """*value* as declared, following whole-value ``${property}`` references to their definition.

    A reference left unresolved is kept as written when an external parent
    may define it (``via`` names that parent), and dropped otherwise: the
    model never guesses a value it cannot read.
    """
    value = value.strip()
    for _ in range(_MAX_PROPERTY_PASSES):
        match = _WHOLE_PROP_RE.fullmatch(value)
        if match is None or match.group(1) not in scope.raw_properties:
            break
        name = match.group(1)
        value = scope.raw_properties[name].strip()
        file, line = scope.origins.get(name, (file, line))
    if not value:
        return None
    if "${" in value:
        resolved = _resolve(value, scope.properties)
        if "${" not in resolved:
            return DeclaredVersion(fact_id, resolved, file, line)
        if scope.external_parent is None:
            return None
        return DeclaredVersion(
            fact_id, value, file, line, via=f"external parent {scope.external_parent.gav}"
        )
    return DeclaredVersion(fact_id, value, file, line)


def _java_level(
    scope: _FactScope, compiler: dict[str, tuple[str, str, int]]
) -> DeclaredVersion | None:
    """The Java language level, from the strongest source the effective POM sets."""
    for kind, key in _JAVA_LEVEL_SOURCES:
        if kind == "compiler" and key in compiler:
            value, file, line = compiler[key]
        elif kind == "property" and key in scope.raw_properties:
            if key == "java.version" and _boot_parent(scope) is None:
                continue
            value = scope.raw_properties[key]
            file, line = scope.origins.get(key, ("", 0))
        else:
            continue
        if (fact := _declared("java", value, file, line, scope)) is not None:
            return fact
    return None


def _matching_entry(
    entries: tuple[tuple[_RawDependency, str], ...],
    scope: _FactScope,
    group_id: str,
    artifact_ids: tuple[str, ...],
    *,
    bom: bool,
) -> tuple[_RawDependency, str] | None:
    """The nearest entry (child over parent) for *group_id* and one of *artifact_ids* with a version.

    With *bom*, only a ``<scope>import</scope>`` entry counts.
    """
    for dependency, declared_in in reversed(entries):
        if not dependency.version or _resolve(dependency.group_id, scope.properties) != group_id:
            continue
        if _resolve(dependency.artifact_id, scope.properties) not in artifact_ids:
            continue
        if not bom or _is_bom_import(dependency, scope):
            return dependency, declared_in
    return None


def _is_bom_import(dependency: _RawDependency, scope: _FactScope) -> bool:
    """``<type>pom</type>`` with ``<scope>import</scope>``: a BOM import."""
    kind = _resolve(dependency.dependency_type, scope.properties).strip().lower()
    return (
        kind == "pom" and _resolve(dependency.scope, scope.properties).strip().lower() == "import"
    )


def _frameworks(
    scope: _FactScope,
    managed: tuple[tuple[_RawDependency, str], ...],
    dependencies: tuple[tuple[_RawDependency, str], ...],
) -> tuple[DeclaredVersion, ...]:
    """Spring Boot from the external parent or its BOM, Spring Framework from its BOM or a pinned core jar."""
    found: dict[str, DeclaredVersion] = {}
    if boot := _boot_parent(scope):
        found["spring-boot"] = boot
    for fact_id, group_id, bom, pinned in _FRAMEWORK_BOMS:
        if fact_id not in found and (
            fact := _managed_framework(fact_id, group_id, bom, pinned, scope, managed, dependencies)
        ):
            found[fact_id] = fact
    return tuple(found[key] for key in sorted(found))


def _boot_parent(scope: _FactScope) -> DeclaredVersion | None:
    """Spring Boot's version when the external parent is a Spring Boot parent POM."""
    parent = scope.external_parent
    if parent is None or parent.group_id != _SPRING_BOOT_GROUP:
        return None
    if parent.artifact_id not in _SPRING_BOOT_PARENTS:
        return None
    return _declared("spring-boot", parent.version, parent.file, parent.line, scope)


def _managed_framework(
    fact_id: str,
    group_id: str,
    bom: str,
    pinned: tuple[str, ...],
    scope: _FactScope,
    managed: tuple[tuple[_RawDependency, str], ...],
    dependencies: tuple[tuple[_RawDependency, str], ...],
) -> DeclaredVersion | None:
    """*fact_id*'s version from its BOM import, else from a pinned *pinned* artifact."""
    entry = _matching_entry(managed, scope, group_id, (bom,), bom=True)
    if entry is None and pinned:
        entry = _matching_entry((*managed, *dependencies), scope, group_id, pinned, bom=False)
    if entry is None:
        return None
    dependency, declared_in = entry
    return _declared(fact_id, dependency.version, declared_in, dependency.line, scope)


def load_maven_reactor(
    repo_root: Path,
    manifest_paths: list[Path] | tuple[Path, ...],
) -> MavenReactor:
    """Resolve the supported local Maven model for the supplied POM files.

    Parent POMs referenced by those files are read on demand when they remain
    inside ``repo_root``.  Reactor module POMs should be supplied by the
    caller's existing bounded repository walk; missing declared modules are
    reported and never discovered with a second unbounded scan.
    """

    root = repo_root.resolve()
    diagnostics: list[MavenModelDiagnostic] = []
    raw_by_path: dict[Path, _RawPom] = {}
    pending = sorted({path.resolve() for path in manifest_paths})

    while pending:
        path = pending.pop(0)
        if path in raw_by_path or not _is_within(path, root):
            continue
        raw = _parse_raw(path, root, diagnostics)
        if raw is None:
            continue
        raw_by_path[path] = raw
        if raw.external_parent_detail:
            diagnostics.append(
                MavenModelDiagnostic(
                    manifest=raw.relative_path,
                    code="external_parent_unsupported",
                    detail=raw.external_parent_detail,
                )
            )
        if raw.parent_path is not None and raw.parent_path not in raw_by_path:
            if raw.parent_path.is_file():
                pending.append(raw.parent_path)
            else:
                diagnostics.append(
                    MavenModelDiagnostic(
                        manifest=raw.relative_path,
                        code="unresolved_parent",
                        detail=_relative(raw.parent_path, root),
                    )
                )

    for raw in raw_by_path.values():
        if raw.parent_path is not None and raw.parent_path not in raw_by_path:
            diagnostics.append(
                MavenModelDiagnostic(
                    manifest=raw.relative_path,
                    code="unresolved_parent",
                    detail=_relative(raw.parent_path, root),
                )
            )

    cache: dict[Path, _EffectivePom | None] = {}
    failed: set[Path] = set()
    failure_codes: dict[Path, str] = {}

    def build(path: Path, stack: tuple[Path, ...]) -> _EffectivePom | None:
        if path in failed:
            return None
        if path in cache:
            return cache[path]
        raw = raw_by_path.get(path)
        if raw is None:
            return None
        if path in stack:
            diagnostics.append(MavenModelDiagnostic(raw.relative_path, "parent_cycle"))
            cycle_paths = stack[stack.index(path) :]
            failed.update(cycle_paths)
            for invalid_path in cycle_paths:
                cache[invalid_path] = None
                failure_codes[invalid_path] = "parent_cycle"
            return None
        if len(stack) >= _MAX_PARENT_DEPTH:
            diagnostics.append(MavenModelDiagnostic(raw.relative_path, "parent_depth_exceeded"))
            depth_paths = set(stack) | {path}
            next_path = raw.parent_path
            while next_path in raw_by_path and next_path not in depth_paths:
                depth_paths.add(next_path)
                next_path = raw_by_path[next_path].parent_path
            failed.update(depth_paths)
            for invalid_path in depth_paths:
                cache[invalid_path] = None
                failure_codes[invalid_path] = "parent_depth_exceeded"
            return None

        has_local_parent = raw.parent_path is not None and raw.parent_path in raw_by_path
        parent = (
            build(raw.parent_path, (*stack, path))
            if raw.parent_path is not None and has_local_parent
            else None
        )
        if has_local_parent and parent is None:
            assert raw.parent_path is not None
            failure_code = failure_codes.get(raw.parent_path, "invalid_parent_chain")
            diagnostics.append(
                MavenModelDiagnostic(
                    raw.relative_path,
                    failure_code,
                    _relative(raw.parent_path, root),
                )
            )
            failed.add(path)
            failure_codes[path] = failure_code
            cache[path] = None
            return None
        if parent is not None:
            declared_parent = (
                _resolve(raw.parent_group_id, parent.properties),
                _resolve(raw.parent_artifact_id, parent.properties),
                _resolve(raw.parent_version, parent.properties),
            )
            effective_parent = (
                parent.project.group_id,
                parent.project.artifact_id,
                parent.project.version or "",
            )
            coordinates_match = all(
                declared == effective or not declared or "${" in declared
                for declared, effective in zip(
                    declared_parent,
                    effective_parent,
                    strict=True,
                )
            )
            if not coordinates_match:
                diagnostics.append(
                    MavenModelDiagnostic(
                        raw.relative_path,
                        "parent_coordinate_mismatch",
                        f"declared={':'.join(declared_parent)} local={':'.join(effective_parent)}",
                    )
                )
                parent = None
        raw_properties = dict(parent.raw_properties) if parent is not None else {}
        raw_properties.update(raw.properties)
        properties = dict(raw_properties)
        property_origins, compiler = _inherited_origins(parent, raw)
        deploy = _inherited_deploy_skip(parent, raw)

        parent_group = parent.project.group_id if parent is not None else raw.parent_group_id
        parent_artifact = (
            parent.project.artifact_id if parent is not None else raw.parent_artifact_id
        )
        parent_version = (
            (parent.project.version or "") if parent is not None else raw.parent_version
        )
        if parent_group:
            properties.setdefault("project.parent.groupId", parent_group)
            properties.setdefault("pom.parent.groupId", parent_group)
        if parent_artifact:
            properties.setdefault("project.parent.artifactId", parent_artifact)
            properties.setdefault("pom.parent.artifactId", parent_artifact)
        if parent_version:
            properties.setdefault("project.parent.version", parent_version)
            properties.setdefault("pom.parent.version", parent_version)

        properties = _resolve_properties(properties)
        group_id = _resolve(raw.group_id or parent_group, properties)
        artifact_id = _resolve(raw.artifact_id, properties)
        version = _resolve(raw.version or parent_version, properties)
        builtins = {
            "project.groupId": group_id,
            "pom.groupId": group_id,
            "project.artifactId": artifact_id,
            "pom.artifactId": artifact_id,
            "project.version": version,
            "pom.version": version,
        }
        properties.update({key: value for key, value in builtins.items() if value})
        properties = _resolve_properties(properties)
        group_id = _resolve(group_id, properties)
        artifact_id = _resolve(artifact_id, properties)
        version = _resolve(version, properties)

        managed_entries = list(parent.managed_entries) if parent is not None else []
        managed_entries.extend((dependency, raw.relative_path) for dependency in raw.managed)
        managed: dict[tuple[str, str, str, str], str] = {}
        managed_scopes: dict[tuple[str, str, str, str], str] = {}
        managed_exclusions: dict[tuple[str, str, str, str], tuple[str, ...]] = {}
        for dependency, _declared_in in managed_entries:
            dep_group = _resolve(dependency.group_id, properties)
            dep_artifact = _resolve(dependency.artifact_id, properties)
            dep_version = _resolve(dependency.version, properties)
            dep_type = _resolve(dependency.dependency_type, properties).strip().lower() or "jar"
            dep_classifier = _resolve(dependency.classifier, properties).strip()
            key = (dep_group, dep_artifact, dep_type, dep_classifier)
            if dep_group and dep_artifact and dep_version and "${" not in dep_version:
                managed[key] = dep_version
            if dep_group and dep_artifact:
                _manage_scope(managed_scopes, key, _resolve(dependency.scope, properties))
                managed_exclusions[key] = _exclusions(dependency, properties)

        dependency_entries = list(parent.dependency_entries) if parent is not None else []
        dependency_entries.extend(
            (dependency, raw.relative_path) for dependency in raw.dependencies
        )
        dependencies_by_key: dict[tuple[str, str, str, str], MavenDependency] = {}
        for dependency, declared_in in dependency_entries:
            dep_group = _resolve(dependency.group_id, properties)
            dep_artifact = _resolve(dependency.artifact_id, properties)
            coordinate = f"{dep_group}:{dep_artifact}"
            dep_type = _resolve(dependency.dependency_type, properties).strip().lower() or "jar"
            dep_classifier = _resolve(dependency.classifier, properties).strip()
            dep_version = _resolve(dependency.version, properties)
            if not dep_version:
                dep_version = managed.get((dep_group, dep_artifact, dep_type, dep_classifier), "")
            unresolved_version = "${" in dep_version
            dep_scope = (
                _resolve(dependency.scope, properties).strip().lower()
                or managed_scopes.get((dep_group, dep_artifact, dep_type, dep_classifier), "")
                or "compile"
            )
            dep_optional_text = _resolve(dependency.optional, properties).strip().lower()
            dep_optional = dep_optional_text == "true"
            unresolved_metadata = any(
                "${" in value for value in (dep_scope, dep_optional_text, dep_type, dep_classifier)
            )
            dep = MavenDependency(
                group_id=dep_group,
                artifact_id=dep_artifact,
                version=dep_version if dep_version and not unresolved_version else None,
                scope=dep_scope,
                optional=dep_optional,
                dependency_type=dep_type,
                classifier=dep_classifier,
                declared_in=declared_in,
                has_unresolved_structural_metadata=unresolved_metadata,
                exclusions=(
                    _exclusions(dependency, properties)
                    + managed_exclusions.get(
                        (dep_group, dep_artifact, dep_type, dep_classifier), ()
                    )
                ),
            )
            if not dep.group_id or not dep.artifact_id or dep.has_unresolved_coordinate:
                diagnostics.append(
                    MavenModelDiagnostic(
                        declared_in,
                        "unresolved_dependency_coordinate",
                        coordinate,
                    )
                )
            if unresolved_version:
                diagnostics.append(
                    MavenModelDiagnostic(
                        declared_in,
                        "unresolved_dependency_version",
                        dep_version,
                    )
                )
            if unresolved_metadata:
                diagnostics.append(
                    MavenModelDiagnostic(
                        declared_in,
                        "unresolved_dependency_metadata",
                        coordinate,
                    )
                )
            dependencies_by_key[
                (dep.group_id, dep.artifact_id, dep.dependency_type, dep.classifier)
            ] = dep

        dependencies = list(dependencies_by_key.values())

        modules: list[str] = []
        for module in raw.modules:
            resolved_module = _resolve(module, properties)
            module_path = (raw.path.parent / resolved_module).resolve()
            if module_path.is_dir():
                module_path /= "pom.xml"
            if not _is_within(module_path, root) or module_path not in raw_by_path:
                diagnostics.append(
                    MavenModelDiagnostic(
                        raw.relative_path,
                        "unresolved_module",
                        resolved_module,
                    )
                )
                continue
            modules.append(_relative(module_path, root))

        scope = _FactScope(
            properties, raw_properties, property_origins, _external_parent(parent, raw)
        )
        project = MavenProject(
            group_id=group_id,
            artifact_id=artifact_id,
            version=version if version and "${" not in version else None,
            packaging=_resolve(raw.packaging, properties),
            manifest=raw.relative_path,
            modules=tuple(modules),
            dependencies=tuple(dependencies),
            java=_java_level(scope, compiler),
            frameworks=_frameworks(scope, tuple(managed_entries), tuple(dependency_entries)),
            build_tools=tuple(
                dict.fromkeys(
                    f"{_resolve(group, properties)}:{_resolve(artifact, properties)}"
                    for group, artifact in raw.build_tools
                )
            ),
            skips_deploy=_skips_deploy(deploy, raw_properties),
        )
        if not group_id or not artifact_id or project.has_unresolved_coordinate:
            diagnostics.append(
                MavenModelDiagnostic(
                    raw.relative_path,
                    "unresolved_project_coordinate",
                    project.coordinate,
                )
            )
        if "${" in version:
            diagnostics.append(
                MavenModelDiagnostic(
                    raw.relative_path,
                    "unresolved_project_version",
                    version,
                )
            )
        cache[path] = _EffectivePom(
            project=project,
            properties=properties,
            raw_properties=raw_properties,
            managed_entries=tuple(managed_entries),
            dependency_entries=tuple(dependency_entries),
            property_origins=property_origins,
            compiler=compiler,
            external_parent=scope.external_parent,
            deploy=deploy,
        )
        return cache[path]

    for path in sorted(raw_by_path):
        build(path, ())

    projects = tuple(
        effective.project for path in sorted(cache) if (effective := cache[path]) is not None
    )
    declared_manifests: list[str] = []
    root_manifest = root / "pom.xml"
    if root_manifest in raw_by_path:
        pending_manifests = [root_manifest]
        seen_manifests: set[Path] = set()
        while pending_manifests:
            manifest_path = pending_manifests.pop(0)
            if manifest_path in seen_manifests:
                continue
            seen_manifests.add(manifest_path)
            raw = raw_by_path.get(manifest_path)
            if raw is None:
                continue
            declared_manifests.append(raw.relative_path)
            effective = cache.get(manifest_path)
            module_properties = (
                effective.properties
                if effective is not None
                else _resolve_properties(raw.properties)
            )
            for module in raw.modules:
                module_path = (raw.path.parent / _resolve(module, module_properties)).resolve()
                if module_path.is_dir():
                    module_path /= "pom.xml"
                if module_path in raw_by_path:
                    pending_manifests.append(module_path)
    elif root_manifest.is_file():
        # A malformed physical root still establishes the reactor boundary.
        # Do not promote unrelated nested example/fixture POMs to standalone
        # workspace projects merely because the root could not be parsed.
        declared_manifests.append("pom.xml")
    unique_diagnostics = tuple(dict.fromkeys(diagnostics))
    return MavenReactor(
        projects=projects,
        diagnostics=unique_diagnostics,
        declared_manifests=tuple(declared_manifests),
    )
