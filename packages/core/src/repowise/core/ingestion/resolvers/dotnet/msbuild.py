"""Parse MSBuild project files (.csproj, .vbproj, Directory.Build.props/targets).

Only the fields repowise actually uses are extracted: ProjectReference,
PackageReference, PackageVersion, RootNamespace, AssemblyName, ImplicitUsings,
project-level <Using Include=...> / <Import Include=...> items, and the
target framework (``TargetFramework(s)``, legacy ``TargetFrameworkVersion``)
with its line. The parser tolerates both SDK-style and legacy XML
(``<Project ToolsVersion="...">``). :func:`declared_runtimes` and
:func:`declared_sdk` read a project's declared .NET versions from it and from
the ``Directory.Build.props`` and ``global.json`` above it.

.vbproj carries the same MSBuild schema as .csproj, so one parser serves both.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

import structlog

from repowise.core.config_text import load_json, load_xml
from repowise.core.fs_walk import UNITY_STATE_DIR_NAMES, glob_via, is_unity_state_dir
from repowise.core.ingestion.declared_versions import DeclaredVersion, json_key_line
from repowise.core.ingestion.xml_lines import parse_with_lines

log = structlog.get_logger(__name__)


#: Directory names never scanned for projects or source. Unity's own (``Library/``,
#: ``Logs/``) are skipped only inside a Unity project and in Unity's spelling, as
#: in the file walk: elsewhere they hold source.
DOTNET_SCAN_SKIP_DIRS: frozenset[str] = frozenset(
    {
        "bin",
        "obj",
        ".vs",
        "node_modules",
        ".git",
        "packages",
        "TestResults",
    }
)
_DOTNET_SCAN_SKIP_DIRS_CASEFOLDED = frozenset(part.casefold() for part in DOTNET_SCAN_SKIP_DIRS)


@dataclass
class MSBuildProject:
    """Parsed MSBuild project file."""

    path: Path  # absolute path to the .csproj
    project_dir: Path  # directory containing the .csproj
    root_namespace: str | None = None
    assembly_name: str | None = None
    implicit_usings: bool = False
    project_references: list[Path] = field(default_factory=list)  # absolute paths to referenced .csproj
    package_references: set[str] = field(default_factory=set)  # NuGet package ids
    project_usings: set[str] = field(default_factory=set)  # <Using Include="X"/> namespaces
    #: The project's ``Sdk`` attribute (``Microsoft.NET.Sdk.Web``).
    sdk: str = ""
    #: ``<Using Include="N.T" Alias="A"/>`` as ``{A: {N.T}}`` (items under different
    #: conditions may give one alias two), the targets of ``Static="true"``
    #: items, and what ``<Using Remove="X"/>`` takes away.
    using_aliases: dict[str, set[str]] = field(default_factory=dict)
    static_usings: set[str] = field(default_factory=set)
    removed_usings: set[str] = field(default_factory=set)
    #: Explicit ``<Compile Include>`` items, ``/``-separated and unevaluated. A
    #: file linked in from outside the project directory (``..\Shared\X.cs``,
    #: ``$(CommonPath)X.cs``) belongs to this project too, which the directory
    #: walk cannot see.
    compile_includes: list[str] = field(default_factory=list)
    package_id: str | None = None  # <PackageId>, the id this project publishes under
    #: Tri-state on purpose: None = the project says nothing, which is not the
    #: same as an explicit <IsPackable>false</IsPackable>.
    is_packable: bool | None = None
    generate_package_on_build: bool = False
    #: An item marked ``Pack="true"`` (an icon, a readme): a file put into the package.
    packs_items: bool = False
    #: Tri-state: True = explicitly set or MSTest SDK; False = explicitly set
    #: false; None = not set by the project (the default).  Using None as the
    #: default lets callers distinguish "explicitly opted out" from "silent",
    #: so a referenced test package can be overridden by IsTestProject=false.
    is_test_project: bool | None = None
    #: The ``package_references`` declared outside any ``Condition``: a shared
    #: build file that adds test packages only ``Condition="'$(IsTestProject)'
    #: == 'true'"`` does not make every project below it a test project.
    unconditional_package_references: set[str] = field(default_factory=set)
    #: Literal ``<PropertyGroup>`` values outside any ``Condition``, keyed
    #: lowercase as MSBuild compares them, for a shared build file's conditions.
    properties: dict[str, str] = field(default_factory=dict)
    #: Properties also set under a ``Condition``, lowercase: their value depends on the build.
    conditioned_properties: set[str] = field(default_factory=set)
    #: ``(package id, version)`` of each ``<PackageReference>``, in file order,
    #: as written; :func:`package_versions` gives the versions that apply.
    package_versions: list[tuple[str, str | None]] = field(default_factory=list)
    #: Each ``<PackageVersion>`` of a ``Directory.Packages.props``, by casefolded
    #: package id. None stands for one under a ``Condition``.
    central_versions: dict[str, set[str | None]] = field(default_factory=dict)
    #: The last unconditioned ``TargetFramework``, ``TargetFrameworks`` and
    #: (legacy) ``TargetFrameworkVersion`` value as written, with its line.
    framework_properties: dict[str, tuple[str, int]] = field(default_factory=dict)
    #: The first target framework written under a ``Condition``, for a reader
    #: that wants any declared target when no unconditioned one exists.
    conditioned_framework: str | None = None
    #: SDK-style (an ``Sdk`` on ``<Project>``, an ``<Sdk>`` or an ``<Import Sdk>``).
    sdk_style: bool = False

    @property
    def first_target_framework(self) -> str | None:
        """The first target framework as written (``net8.0``, ``v4.7.2``, ``$(Tfm)``), or None.

        An unconditioned declaration first, else the first conditioned one.
        """
        for tag in _FRAMEWORK_PROPERTIES:
            if tag in self.framework_properties:
                return self.framework_properties[tag][0].split(";")[0].strip() or None
        return self.conditioned_framework

    @property
    def name(self) -> str:
        """Display name — the .csproj filename without extension."""
        return self.path.stem

    @property
    def published_id(self) -> str | None:
        """The id this project publishes a package under, or None when it does not.

        Packability is opt-in, never assumed: an SDK-style project is packable
        by default, so treating silence as yes would make every internal
        project in a solution a published library.
        """
        if self.is_packable is False:
            return None
        opted_in = self.is_packable or self.generate_package_on_build or self.packs_items
        if not opted_in and self.package_id is None:
            return None
        return self.package_id or self.assembly_name or self.path.stem


# Strip XML namespace prefix from a tag — MSBuild docs say the namespace
# is optional in SDK-style projects but legacy projects use
# ``http://schemas.microsoft.com/developer/msbuild/2003``.
def _local(tag: str) -> str:
    return tag.split("}", 1)[1] if tag.startswith("{") else tag


def _bool(value: str | None) -> bool:
    return (value or "").strip().lower() in ("true", "enable", "1")


def tristate(value: str | None) -> bool | None:
    """None for anything that is not a literal boolean.

    ``<IsPackable>$(PublishLibraries)</IsPackable>`` is the normal way to
    centralise the flag; reading an unevaluated property as ``false`` would
    record an unknown as an explicit no.
    """
    text = (value or "").strip().lower()
    if text in ("true", "enable", "1"):
        return True
    return False if text in ("false", "disable", "0") else None


def _compile_items(include: str | None) -> list[str]:
    """The ``;``-separated items of a ``<Compile Include>``, wildcards dropped."""
    items = (item.strip().replace("\\", "/") for item in (include or "").split(";"))
    return [item for item in items if item and "*" not in item]


def conditioned_ids(root: ET.Element) -> set[int]:
    """Ids of the elements a ``Condition`` applies to, itself or an ancestor's."""
    return {
        id(element)
        for scope in root.iter()
        if scope.get("Condition") is not None
        for element in scope.iter()
    }


def _build_dependent_ids(root: ET.Element) -> set[int]:
    """:func:`conditioned_ids`, plus what a ``<Choose>``'s ``<Otherwise>`` or a
    ``<Target>`` holds: a version read there is not the one every build uses."""
    scopes = (e for e in root.iter() if _local(e.tag) in ("Otherwise", "Target"))
    return conditioned_ids(root) | {id(element) for scope in scopes for element in scope.iter()}


def _add_project_reference(project: MSBuildProject, elem: ET.Element) -> None:
    include = elem.get("Include")
    if include:
        # ProjectReference paths use Windows-style backslashes by convention;
        # normalise and resolve relative to the .csproj.
        rel = include.replace("\\", "/")
        project.project_references.append((project.project_dir / rel).resolve())


def _add_using(project: MSBuildProject, elem: ET.Element) -> None:
    # <Using Include="X"/> is the C# form, <Import Include="X"/> the VB one;
    # MSBuild's own <Import Project="..."/> carries no Include.
    if removed := elem.get("Remove"):
        project.removed_usings.update(ns.strip() for ns in removed.split(";"))
    include = (elem.get("Include") or "").strip()
    if not include:
        return
    project.project_usings.add(include)
    if alias := elem.get("Alias"):
        project.using_aliases.setdefault(alias.strip(), set()).add(include)
    elif _bool(elem.get("Static")):
        project.static_usings.add(include)


#: A version a condition decides. Read as a property nothing sets, so it
#: expands to None, and unlike None it never falls back to the central version.
_SET_BY_CONDITION = "$(set_by_condition)"


def _own_version(elem: ET.Element, conditioned: set[int]) -> str | None:
    """An item's ``VersionOverride`` or ``Version``; None when it writes neither."""
    for tag in ("VersionOverride", "Version"):
        if value := elem.get(tag):
            return value
        children = [c for c in elem if _local(c.tag) == tag and c.text]
        if children:
            varies = any(id(c) in conditioned for c in children)
            return _SET_BY_CONDITION if varies else children[-1].text
    return None


def _add_package_reference(
    project: MSBuildProject, elem: ET.Element, conditioned: bool, version: str | None
) -> None:
    include, update = elem.get("Include"), elem.get("Update")
    if pkg := include or update:
        project.package_references.add(pkg.strip())
        project.package_versions.append((pkg.strip(), version))
        # An ``Update`` only changes a reference that exists, so it never makes a
        # shared build file declare tests.
        if include and not conditioned:
            project.unconditional_package_references.add(pkg.strip())


_PROPERTY_TAGS = frozenset(
    {
        "RootNamespace",
        "AssemblyName",
        "ImplicitUsings",
        "PackageId",
        "IsPackable",
        "GeneratePackageOnBuild",
        "IsTestProject",
    }
)


def _apply_property(project: MSBuildProject, tag: str, elem: ET.Element, conditioned: bool) -> None:
    """Read one literal project property into *project*; empty ones are skipped."""
    if not elem.text:
        return
    text = elem.text.strip()
    if tag == "RootNamespace":
        project.root_namespace = text
    elif tag == "AssemblyName":
        project.assembly_name = text
    elif tag == "PackageId":
        project.package_id = text
    elif tag == "ImplicitUsings":
        project.implicit_usings = _bool(elem.text)
    elif tag == "GeneratePackageOnBuild":
        project.generate_package_on_build = _bool(elem.text)
    elif tag == "IsPackable":
        # Last literal wins; a conditional PropertyGroup is not evaluated.
        if (packable := tristate(elem.text)) is not None:
            project.is_packable = packable
    elif tag == "IsTestProject" and not conditioned and (flag := tristate(elem.text)) is not None:
        project.is_test_project = flag


def _collect_properties(
    project: MSBuildProject,
    group: ET.Element,
    conditioned: set[int],
    varying: set[int],
    lines: dict[ET.Element, int],
) -> None:
    """Literal ``<PropertyGroup>`` values outside any ``Condition``, and the target framework."""
    for prop in group:
        tag, text = _local(prop.tag), (prop.text or "").strip()
        if tag in _FRAMEWORK_PROPERTIES:
            _record_framework(project, tag, text, lines.get(prop, 0), id(prop) in conditioned)
        if id(prop) in varying:
            project.conditioned_properties.add(tag.lower())
        if not prop.text or id(prop) in conditioned:
            continue
        project.properties[tag.lower()] = text


def _record_framework(project: MSBuildProject, tag: str, text: str, line: int, conditioned: bool) -> None:
    """Keep the last unconditioned target-framework value (an empty one clears it)."""
    if conditioned:
        if text and project.conditioned_framework is None:
            project.conditioned_framework = text.split(";")[0].strip() or None
    elif text:
        project.framework_properties[tag] = (text, line)
    else:
        project.framework_properties.pop(tag, None)


# The SDK multi-targets only when ``TargetFramework`` is empty, so the singular wins.
_FRAMEWORK_PROPERTIES = ("TargetFramework", "TargetFrameworks", "TargetFrameworkVersion")


def _is_sdk_style(root: ET.Element) -> bool:
    """``<Project Sdk=...>``, an ``<Sdk Name=...>`` child or an ``<Import ... Sdk=...>``."""
    if root.get("Sdk"):
        return True
    return any(
        _local(child.tag) == "Sdk" or (_local(child.tag) == "Import" and child.get("Sdk"))
        for child in root
    )


def parse_csproj(csproj_path: Path) -> MSBuildProject | None:
    """Parse a single .csproj file. Returns None on parse failure."""
    try:
        root, lines = parse_with_lines(csproj_path)
    except (ET.ParseError, OSError) as exc:
        log.debug("Failed to parse csproj", path=str(csproj_path), error=str(exc))
        return None

    project = MSBuildProject(path=csproj_path.resolve(), project_dir=csproj_path.parent.resolve())
    project.sdk = root.get("Sdk") or ""
    project.sdk_style = _is_sdk_style(root)
    project.is_test_project = True if "mstest.sdk" in project.sdk.lower() else None
    conditioned = conditioned_ids(root)
    varying = _build_dependent_ids(root)

    for elem in root.iter():
        tag = _local(elem.tag)
        project.packs_items |= _bool(elem.get("Pack"))

        if tag in _PROPERTY_TAGS:
            _apply_property(project, tag, elem, id(elem) in conditioned)
        elif tag == "ProjectReference":
            _add_project_reference(project, elem)
        elif tag == "Compile":
            project.compile_includes.extend(_compile_items(elem.get("Include")))
        elif tag == "PackageReference":
            _add_package_reference(
                project, elem, id(elem) in conditioned, _own_version(elem, varying)
            )
        elif tag == "PackageVersion" and (pkg := elem.get("Include") or elem.get("Update")):
            version = None if id(elem) in varying else _own_version(elem, varying)
            project.central_versions.setdefault(pkg.strip().casefold(), set()).add(version)
        elif tag in ("Using", "Import"):
            _add_using(project, elem)
        elif tag == "PropertyGroup":  # a conditioned group adds only its target framework
            _collect_properties(project, elem, conditioned, varying, lines)

    return project


BUILD_PROPS = "Directory.Build.props"
_SHARED_BUILD_FILES = (BUILD_PROPS, "Directory.Build.targets")

# ``'$(Name)' == 'value'``, the one condition shape read; any other is unknown.
_PROPERTY_CONDITION_RE = re.compile(r"^\s*'\$\((\w+)\)'\s*(==|!=)\s*'([^'$]*)'\s*$")


def _condition_holds(condition: str, properties: dict[str, str]) -> bool:
    """Whether *condition* holds for *properties*; False when that is unknown.

    Unknown is any shape but a literal comparison, or a property the project
    file does not set: it may come from the SDK or another imported file.
    """
    match = _PROPERTY_CONDITION_RE.match(condition)
    if match is None or match.group(1).lower() not in properties:
        return False
    name, op, value = match.groups()
    equal = properties[name.lower()].lower() == value.lower()
    return equal if op == "==" else not equal


# {shared build file: each ``<Using Include>`` item with the conditions over it}
SharedUsings = dict[Path, tuple[tuple[str, tuple[str, ...]], ...]]


def shared_build_usings(project: MSBuildProject, repo_root: Path, cache: SharedUsings) -> set[str]:
    """``<Using Include>`` items the nearest ``Directory.Build.props`` and
    ``.targets`` above *project* give it, each file read once per *cache*.

    MSBuild imports only the nearest of each name. An item under a condition
    counts when the condition compares a property the project file sets
    literally (``'$(IncludeUsings)' == 'true'``); any other condition drops it.
    Ceiling: a ``<Using Remove>`` and a nearest file importing its parent are
    not read.
    """
    usings: set[str] = set()
    for name in _SHARED_BUILD_FILES:
        path = _nearest_above(project.project_dir, repo_root, name)
        if path is None:
            continue
        if path not in cache:
            cache[path] = _using_items(path)
        for ns, conditions in cache[path]:
            if all(_condition_holds(c, project.properties) for c in conditions):
                usings.add(ns)
    return usings


def _using_items(path: Path) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Each ``<Using Include>`` (C#) or ``<Import Include>`` (VB) item in *path*,
    with the ``Condition`` on it and on each element around it."""
    try:
        root = load_xml(path.read_bytes(), path)
    except (ET.ParseError, OSError):
        return ()
    parents = {child: parent for parent in root.iter() for child in parent}
    items = []
    for elem in root.iter():
        ns = elem.get("Include") if _local(elem.tag) in ("Using", "Import") else None
        if not ns:
            continue
        conditions = []
        node: ET.Element | None = elem
        while node is not None:
            if node.get("Condition") is not None:
                conditions.append(node.get("Condition"))
            node = parents.get(node)
        items.append((ns.strip(), tuple(conditions)))
    return tuple(items)


def _nearest_above(start: Path, repo_root: Path, name: str) -> Path | None:
    """The first *name* in *start* or a directory above it, up to *repo_root*."""
    if not start.is_relative_to(repo_root):
        return None
    for directory in (start, *start.parents):
        candidate = directory / name
        if candidate.is_file():
            return candidate
        if directory == repo_root:
            return None
    return None


# .NET Framework TFMs have no dot (``net48``, ``net462``, ``net35``); .NET 5+ has one (``net8.0``).
_FRAMEWORK_TFM_RE = re.compile(r"net[1-4]\d*$")
_CORE_TFM_RE = re.compile(r"(?:netcoreapp\d|net\d+\.\d)")
_PROPERTY_REF_RE = re.compile(r"\$\((\w+)\)")
_GLOBAL_JSON = "global.json"

# Parsed ``Directory.Build.props`` by path, None when unreadable; one per index run.
SharedProps = dict[Path, "MSBuildProject | None"]


def runtime_id(tfm: str) -> str | None:
    """``dotnet-framework`` for a .NET Framework TFM or version, ``dotnet`` for .NET Core and 5+.

    ``netstandard`` for a .NET Standard TFM, which is no runtime; None for
    any other (``uap10.0``, ``monoandroid``).
    """
    low = tfm.strip().lower()
    if low.startswith("v") or _FRAMEWORK_TFM_RE.fullmatch(low):
        return "dotnet-framework"
    if _CORE_TFM_RE.match(low):
        return "dotnet"
    return "netstandard" if low.startswith("netstandard") else None


def _expand(value: str, properties: list[dict[str, str]]) -> str | None:
    """*value* with each ``$(Name)`` read from *properties* (first holder wins); None when one is unknown."""
    missing = False

    def sub(match: re.Match[str]) -> str:
        nonlocal missing
        name = match.group(1).lower()
        found = next((props[name] for props in properties if name in props), None)
        if found is None or "$(" in found:
            missing = True
            return match.group(0)
        return found

    expanded = _PROPERTY_REF_RE.sub(sub, value)
    return None if missing else expanded


def _shared_props(
    project: MSBuildProject, repo_root: Path, cache: SharedProps, name: str = BUILD_PROPS
) -> MSBuildProject | None:
    """The nearest *name* (``Directory.Build.props``) above *project*, parsed once per *cache*."""
    path = _nearest_above(project.project_dir, repo_root, name)
    if path is None:
        return None
    if path not in cache:
        cache[path] = parse_csproj(path)
    return cache[path]


def effective_properties(
    project: MSBuildProject, repo_root: Path, cache: SharedProps
) -> dict[str, str]:
    """*project*'s literal properties over those of the nearest ``Directory.Build.props``."""
    shared = _shared_props(project, repo_root, cache)
    return {**(shared.properties if shared else {}), **project.properties}


CENTRAL_PACKAGES = "Directory.Packages.props"


def package_versions(
    project: MSBuildProject, repo_root: Path, cache: SharedProps
) -> dict[str, str | None]:
    """Each package *project* references with the one version that applies, or None.

    The reference's own version (``VersionOverride`` first), else with
    ``ManagePackageVersionsCentrally`` on, the nearest ``Directory.Packages.props``'s.
    ``$(Name)`` is read from the literal properties of the project, that file and
    the nearest ``Directory.Build.props``. None when a property is unknown or set
    under a condition, or when conditions give a package several versions.
    Ceiling: an ``<Import>`` chain, ``GlobalPackageReference`` and packages a
    ``Directory.Build.props`` adds to every project are not read.
    """
    repo_root = repo_root.resolve()
    central = _shared_props(project, repo_root, cache, CENTRAL_PACKAGES)
    shared = _shared_props(project, repo_root, cache)
    sources = [s for s in (project, central, shared) if s is not None]
    varying = {name for s in sources for name in s.conditioned_properties}
    properties = [{k: v for k, v in s.properties.items() if k not in varying} for s in sources]
    managed = _expand("$(ManagePackageVersionsCentrally)", properties) or ""
    pins: dict[str, set[str | None]] = {}
    # A project may restate a central version (``<PackageVersion Update>``): both
    # are kept, so a package they disagree on stays unknown.
    for source in (central, project) if central and managed.lower() == "true" else ():
        for key, raws in source.central_versions.items():
            pins.setdefault(key, set()).update(raws)

    names: dict[str, str] = {}
    found: dict[str, set[str | None]] = {}
    for name, own in project.package_versions:
        key = name.casefold()
        raws = {own} if own else pins.get(key, {None})
        names.setdefault(key, name)
        found.setdefault(key, set()).update(_expand(raw.strip(), properties) if raw else None for raw in raws)
    return {names[k]: next(iter(v)) if len(v) == 1 else None for k, v in found.items() if k}


def _rel(path: Path, repo_root: Path) -> str:
    try:
        return path.relative_to(repo_root).as_posix()
    except ValueError:
        return path.name


def declared_runtimes(
    project: MSBuildProject, repo_root: Path, cache: SharedProps
) -> tuple[DeclaredVersion, ...]:
    """The .NET runtimes *project* targets, one per target framework, as declared.

    Read from the project, else from the nearest ``Directory.Build.props``
    (MSBuild imports only the nearest). ``$(Name)`` values are read from
    the literal properties of both files; a value still unknown is left
    out. A ``netstandard`` target counts, as ``dotnet``, only when it is
    the sole one. Ceiling: an ``<Import>`` chain, a ``Directory.Build.targets``
    and a conditioned target framework are not read.
    """
    repo_root = repo_root.resolve()
    shared = _shared_props(project, repo_root, cache)
    properties = [project.properties] + ([shared.properties] if shared else [])
    for source in (project, shared):
        if source is None:
            continue
        found = _runtimes_in(source, properties, _rel(source.path, repo_root))
        if found:
            return found
    return ()


def _runtimes_in(
    source: MSBuildProject, properties: list[dict[str, str]], file: str
) -> tuple[DeclaredVersion, ...]:
    """The runtimes *source*'s own target-framework properties declare."""
    declared = source.framework_properties
    for tag in _FRAMEWORK_PROPERTIES:
        if tag not in declared:
            continue
        raw, line = declared[tag]
        value = _expand(raw, properties)
        if value is None:
            continue
        tfms = [t.strip() for t in value.split(";") if t.strip()]
        ids = [runtime_id(t) for t in tfms]
        if ids == ["netstandard"]:
            return (DeclaredVersion("dotnet", tfms[0], file, line),)
        found = tuple(
            DeclaredVersion(rid, tfm, file, line)
            for tfm, rid in zip(tfms, ids, strict=True)
            if rid in ("dotnet", "dotnet-framework")
        )
        if found:
            return found
    return ()


# ``global.json`` allows ``//`` and ``/* */`` comments; strings are matched first so a URL survives.
_JSON_COMMENT_RE = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.DOTALL)


def global_json_sdk(text: str) -> str | None:
    """The ``sdk.version`` a ``global.json`` pins, or None. A leading BOM and comments are allowed."""
    text = _JSON_COMMENT_RE.sub(lambda m: m.group(1) or "", text.lstrip("\ufeff"))
    try:
        sdk = load_json(text, _GLOBAL_JSON).get("sdk")
    except (ValueError, AttributeError):
        return None
    version = sdk.get("version") if isinstance(sdk, dict) else None
    return version if isinstance(version, str) and version else None


def declared_sdk(project_dir: Path, repo_root: Path) -> DeclaredVersion | None:
    """The ``dotnet-sdk`` pin of the nearest ``global.json`` at or above *project_dir*, or None."""
    repo_root = repo_root.resolve()
    path = _nearest_above(project_dir, repo_root, _GLOBAL_JSON)
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    version = global_json_sdk(text)
    if version is None:
        return None
    return DeclaredVersion("dotnet-sdk", version, _rel(path, repo_root), json_key_line(text, "sdk", "version"))


def _find_project_files(
    repo_path: Path,
    pattern: str,
    *,
    prune_nested_git: bool = True,
    snapshot: Any | None = None,
) -> list[Path]:
    out: list[Path] = []
    for proj in glob_via(snapshot, repo_path, pattern, prune_nested_git=prune_nested_git):
        if path_has_dotnet_scan_skip_dir(proj, repo_path):
            continue
        out.append(proj)
    return out


def find_csproj_files(
    repo_path: Path, *, prune_nested_git: bool = True, snapshot: Any | None = None
) -> list[Path]:
    """Return all .csproj files under *repo_path*, skipping bin/obj output."""
    return _find_project_files(
        repo_path, "*.csproj", prune_nested_git=prune_nested_git, snapshot=snapshot
    )


def find_vbproj_files(
    repo_path: Path, *, prune_nested_git: bool = True, snapshot: Any | None = None
) -> list[Path]:
    """Return all .vbproj files under *repo_path*, skipping bin/obj output."""
    return _find_project_files(
        repo_path, "*.vbproj", prune_nested_git=prune_nested_git, snapshot=snapshot
    )


def path_has_dotnet_scan_skip_dir(path: Path, repo_root: Path) -> bool:
    """Return True when *path* lives under a dotnet-skip directory in *repo_root*."""
    try:
        parts = path.relative_to(repo_root).parts
    except ValueError:
        repo_root, parts = Path(path.anchor), path.parts
    if any(part.casefold() in _DOTNET_SCAN_SKIP_DIRS_CASEFOLDED for part in parts):
        return True
    return any(
        part in UNITY_STATE_DIR_NAMES and is_unity_state_dir(repo_root.joinpath(*parts[: i + 1]))
        for i, part in enumerate(parts[:-1])
    )
