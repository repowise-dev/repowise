"""Name-granular reachability for C#.

C# has no file import graph. A ``using X.Y`` names a namespace, a type in the
file's own namespace needs no ``using`` at all, and ``new T()``, ``throw new
T()``, an extension-method call and a WinForms ``*.Designer.cs`` file (skipped
as generated) leave no file-level edge either. So ``in_degree == 0`` on a
``.cs`` file is mostly a property of the language, not evidence of deadness:
on one 3.5k-file C# repository about 86% of the files reported unreachable
were named by another file of their own project.

This module answers the question C# lets us ask instead: **is any type the
file declares named in another file that could see it?** "Could see it" is the
declaring file's own project or any project that references it, through the
csproj ``ProjectReference`` graph the C# resolver already indexed. A static
class holding extension methods also counts as named when one of those methods
is invoked as a member (``x.Fit()``) in that scope. A file carrying
assembly-level attributes or ``global using`` directives acts on its whole
assembly and is never dead.

It only rescues, never accuses, so every approximation is chosen to err toward
"named". A comment mention does not count (doc comments ``cref`` dead types
all the time), but a string does, since ``Type.GetType("Ns.Foo")`` is a use.
Two same-named types in scope both count as named: binding the name to the
right one would need the semantic model, and a wrong "dead" is worse than a
missed one. A use from a file that is itself unreachable still counts, so a
cluster of dead files that only name each other stays hidden; propagating
deadness through an unreliable edge set would turn one wrong verdict into
several.

A file linked into another project by ``<Compile Include>`` is visible from
that project too. Ceiling: items pulled in through ``.projitems`` / ``.props``
imports or wildcards, and reflection by a computed name, are not seen. Both
leave a finding as it was before this pass existed.

A plugin host names no implementation at all: ``GetExports<IScheduledTask>()``
instantiates every loaded type assignable to the interface. A concrete class
that inherits, directly or transitively, from a type the repository's source
scans for (:mod:`.csharp_scans`) or a host does (PowerShell's module hooks), or that MEF exports, counts as named too.
A DI registration that names the implementation
(``AddScoped<IFoo, Foo>()``) needs no rule: the name rescue already sees it.
"""

from __future__ import annotations

import os
import posixpath
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from functools import cached_property
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from ...ingestion.resolvers.dotnet.namespace_map import STRING_OR_COMMENT_PATTERN
from ...ingestion.type_names import bare_type_name
from .constants import VIEW_COMMENT, VIEW_SUFFIXES, never_flag_match
from .csharp_scans import TAG_HELPER_CONTRACT, read_scans
from .decorator_rules import attribute_names, unknown_mark
from .file_reachability import CSHARP_SUFFIX, has_dependency_importer

#: Sources a C# type can be named from. ``.vb`` because a mixed solution can
#: use a C# project's types; the markup forms because they name types as
#: elements, ``x:Class`` and ``x:Type`` values.
_SCANNED_SUFFIXES: tuple[str, ...] = (".cs", ".vb", ".xaml", ".axaml", ".razor", ".cshtml")

_TYPE_KINDS: frozenset[str] = frozenset({"class", "interface", "struct", "enum", "record"})

#: A string literal (kept, so a ``//`` in a URL is not a comment) or a comment.
_STRING_OR_COMMENT = re.compile(STRING_OR_COMMENT_PATTERN.encode(), re.DOTALL)
_IDENT = re.compile(rb"[A-Za-z_][A-Za-z0-9_]*")
_MEMBER = re.compile(rb"\.\s*([A-Za-z_][A-Za-z0-9_]*)")
#: An ending a use leaves off: ``[NotNullWhen(...)]`` names
#: ``NotNullWhenAttribute``. A view names ``CategoryMenuViewComponent`` as
#: ``Component.InvokeAsync("CategoryMenu")``, read by :func:`_view_components`.
_VIEW_COMPONENT = b"ViewComponent"
_DROPPED_ENDINGS: tuple[bytes, ...] = (b"Attribute",)
#: ``<vc:category-menu>``, the tag form of a view component.
_VIEW_COMPONENT_TAG = re.compile(rb"<vc:([a-z0-9-]+)")
#: ``{wpf:Text Key}`` or, in the default namespace, ``{Text Key}``: XAML names
#: the markup extension ``TextExtension``.
_MARKUP_EXTENSION = re.compile(rb"\{[ \t]*(?:[A-Za-z_]\w*:)?([A-Za-z_]\w*)")
#: ``Component.InvokeAsync("CategoryMenu")``, the call form of a view component.
#: A string literal holding one identifier: ``"CategoryWidget"``.
_STRING_WORD = re.compile(rb'"([A-Za-z_][A-Za-z0-9_]*)"')
_VIEW_COMPONENT_CALL = re.compile(rb"\bComponent\s*\.\s*InvokeAsync\s*\(\s*\"(\w+)\"")
_MARKUP_SUFFIXES: tuple[str, ...] = (".xaml", ".axaml")
#: An extension method's first parameter; a long signature wraps after ``(``.
_THIS_PARAM = re.compile(r"\(\s*this\s")
#: ``delegate void Handler(...)``: the parser emits no symbol for a delegate.
_DELEGATE_DECL = re.compile(rb"\bdelegate\s+[\w<>\[\],.?\s]+?\s([A-Za-z_]\w*)\s*[<(]")
#: Assembly- or module-wide code: ``[assembly: ...]``, ``[module: ...]`` and
#: ``global using``. ``AssemblyInfo.cs``, ``GlobalSuppressions.cs``,
#: ``GlobalUsings.cs`` and ``TypeForwardedTo`` shims are made of it and named
#: by nothing, so a file declaring no type that holds any of it is never dead.
_ASSEMBLY_LEVEL = re.compile(
    rb"^[ \t]*(?:\[[ \t]*(?:assembly|module)[ \t]*:|global[ \t]+using[ \t])", re.MULTILINE
)
#: The same minus ``SuppressMessage``. An attribute that changes the assembly
#: (``InternalsVisibleTo``, ``TypeForwardedTo``, a ``global using``) keeps even
#: a file that also declares types; a suppression parked above a class does not.
_ASSEMBLY_EFFECT = re.compile(
    rb"^[ \t]*(?:\[[ \t]*(?:assembly|module)[ \t]*:"
    rb"(?![ \t]*(?:System\.Diagnostics\.CodeAnalysis\.)?SuppressMessage)|global[ \t]+using[ \t])",
    re.MULTILINE,
)


#: Library base classes and the contract each implements, so a class deriving
#: one is found by a scan for the contract: FluentValidation, FluentMigrator.
_LIBRARY_HERITAGE: Mapping[str, frozenset[str]] = {
    "AbstractValidator": frozenset({"IValidator"}),
    "Migration": frozenset({"MigrationBase"}),
    "ForwardOnlyMigration": frozenset({"MigrationBase"}),
    "AutoReversingMigration": frozenset({"MigrationBase"}),
    "MigrationBase": frozenset({"IMigration"}),
}
#: Contracts a host outside the repository scans every loaded assembly for: PowerShell runs
#: these when a binary module is imported and removed.
_HOST_CONTRACTS: frozenset[str] = frozenset(
    {"IModuleAssemblyInitializer", "IModuleAssemblyCleanup"}
)
#: Every ASP.NET Core tag helper class is named ``*TagHelper``
#: (see :func:`_parents_by_name`).
_TAG_HELPER_SUFFIX = "TagHelper"
#: The attribute that says which element a tag helper rewrites. It marks one
#: whose heritage does not (``LabelTagHelper : Microsoft...LabelTagHelper``
#: reads as a class deriving itself).
_TAG_HELPER_ATTRIBUTES: frozenset[str] = frozenset(
    {"HtmlTargetElement", "HtmlTargetElementAttribute"}
)
#: Attributes that register the class they sit on: MEF's ``[Export]``, ABP's
#: ``[ExposeServices]`` and ``[Dependency]``, and the source-generated DI
#: registrations ``[RegisterSingleton<IFoo, Foo>]``, ``[RegisterScoped]`` and
#: ``[RegisterTransient]`` (Injectio). MEF's ``[InheritedExport]`` on a base type
#: exports every type deriving from it.
_EXPORT_ATTRIBUTES: frozenset[str] = frozenset(
    {
        name + ending
        for name in (
            "Export",
            "ExposeServices",
            "Dependency",
            "RegisterSingleton",
            "RegisterScoped",
            "RegisterTransient",
        )
        for ending in ("", "Attribute")
    }
)
_INHERITED_EXPORT_ATTRIBUTES: frozenset[str] = frozenset(
    {"InheritedExport", "InheritedExportAttribute"}
)
#: ``[ComVisible(true)]``: COM clients create the class, so nothing in the
#: repository has to. Matched anywhere in one bracketed list (the parser keeps a
#: list as one decorator), with a ``type:`` target, a ``global::`` or namespace
#: qualifier, or ``visibility: true``. A comma or the attribute inside a string or
#: comment in the list is not lexed, and ``[assembly: ComVisible(true)]`` is out
#: of scope: it would hold every public type.
_COM_VISIBLE = re.compile(
    r"(?:^(?:\s*type\s*:)?|,)\s*(?:[A-Za-z_]\w*::)?(?:[A-Za-z_]\w*\.)*"
    r"ComVisible(?:Attribute)?\s*\(\s*(?:visibility\s*:\s*)?true\s*\)"
)
#: A list target other than ``type:`` (``assembly:``, ``property:``...): it applies
#: to the whole list, so ComVisible in it never marks the type. ``global::`` is a
#: qualifier, not a target.
_NON_TYPE_TARGET = re.compile(r"\s*(?!type\b)[A-Za-z_]\w*\s*:(?!:)")
_HERITAGE_EDGE_TYPES: frozenset[str] = frozenset({"extends", "implements"})


def _code_only(blob: bytes) -> bytes:
    """*blob* with C-style comments replaced by a space; strings kept."""
    if b"/" not in blob:
        return blob
    # A template rather than a callback keeps the substitution in C: a string
    # is put back (plus a space), a comment becomes the space.
    return _STRING_OR_COMMENT.sub(rb"\1 ", blob)


def _partner_paths(path: str) -> frozenset[str]:
    """Files that are halves of *path* rather than users of it.

    ``Foo.xaml`` / ``Foo.xaml.cs`` and ``Foo.cs`` / ``Foo.Designer.cs`` are one
    class split by tooling: the markup or designer half names the type because
    it *is* the type, which says nothing about whether anyone uses it.
    """
    stem = path[: -len(".cs")]
    if stem.endswith(".xaml"):
        stem = stem[: -len(".xaml")]
    return frozenset(
        f"{stem}{suffix}"
        for suffix in (
            ".xaml",
            ".xaml.cs",
            ".axaml",
            ".axaml.cs",
            ".Designer.cs",
            ".designer.cs",
            ".cs",
        )
    ) - {path}


class _ProjectScopes:
    """Which project each scanned file belongs to, and who can see a project."""

    def __init__(self, dotnet_index: Any | None) -> None:
        self._dir_to_project: dict[str, str] = {}
        self._linked_by: dict[str, set[str]] = {}
        self._referenced_by: dict[str, set[str]] = {}
        self._users: dict[str, frozenset[str]] = {}
        if dotnet_index is None:
            return
        root = Path(dotnet_index.repo_path)
        for csproj, project in dotnet_index.projects.items():
            rel = _relative(project.project_dir, root)
            if rel is None:
                continue
            self._dir_to_project.setdefault(rel, str(csproj))
            for item in project.compile_includes:
                self._linked_by.setdefault(_link_key(rel, item), set()).add(str(csproj))
        self._referenced_by = _referencing_projects(dotnet_index)

    def project_of(self, path: str) -> str | None:
        """The innermost project enclosing repo-relative *path*, if any."""
        for parent in PurePosixPath(path).parents:
            project = self._dir_to_project.get("" if str(parent) == "." else parent.as_posix())
            if project is not None:
                return project
        return None

    def seen_from(self, path: str) -> frozenset[str] | None:
        """Projects whose files can name a type *path* declares; None for any.

        Its own project and the projects linking it in by ``<Compile
        Include>``, each with every project that references it. A link spelled
        through an MSBuild property is matched by file name, so two same-named
        files widen each other's scope, which only widens a rescue. A file
        outside every project could be compiled from anywhere, so it is
        visible from anywhere.
        """
        own = self.project_of(path)
        if own is None:
            return None
        projects = {own}
        for key in (path.lower(), _NAME_KEY + PurePosixPath(path).name.lower()):
            projects |= self._linked_by.get(key, set())
        return frozenset().union(*(self._users_of(project) for project in projects))

    def _users_of(self, project: str) -> frozenset[str]:
        """*project* and every project referencing it, directly or transitively.

        SDK-style projects flow references transitively, and over-including
        only widens a rescue.
        """
        cached = self._users.get(project)
        if cached is not None:
            return cached
        seen = {project}
        stack = [project]
        while stack:
            for user in self._referenced_by.get(stack.pop(), ()):
                if user not in seen:
                    seen.add(user)
                    stack.append(user)
        self._users[project] = frozenset(seen)
        return self._users[project]


#: Prefix of a ``<Compile Include>`` key matched by file name alone.
_NAME_KEY = "*/"


def _link_key(project_dir: str, item: str) -> str:
    """Lookup key for one ``<Compile Include>`` item of a project.

    The repo-relative path when the item can be resolved without evaluating
    MSBuild, else the file name under :data:`_NAME_KEY`. Lower-cased: .NET
    builds mostly run on case-insensitive file systems.
    """
    if "$(" in item:
        return _NAME_KEY + PurePosixPath(item).name.lower()
    return posixpath.normpath(posixpath.join(project_dir, item)).lower()


def _referencing_projects(dotnet_index: Any) -> dict[str, set[str]]:
    """Project -> the projects whose ``ProjectReference`` names it.

    A reference spelled through an MSBuild property
    (``$(LibrariesProjectRoot)Foo/src/Foo.csproj``) resolves to no file, so it
    is matched to the projects with that file name instead.
    """
    by_name: dict[str, list[str]] = {}
    for csproj in dotnet_index.projects:
        by_name.setdefault(Path(csproj).name.lower(), []).append(str(csproj))

    def targets(ref: Path) -> list[str]:
        if ref in dotnet_index.projects:
            return [str(ref)]
        return by_name.get(ref.name.lower(), [])

    referenced_by: dict[str, set[str]] = {}
    for csproj, refs in dotnet_index.project_refs_by_proj.items():
        for target in (t for ref in refs for t in targets(ref)):
            referenced_by.setdefault(target, set()).add(str(csproj))
    return referenced_by


def _relative(path: Path, root: Path) -> str | None:
    """*path* relative to *root* in posix form; both already resolved.

    String slicing, not ``Path.relative_to``: this runs once per walked C#
    file, and the pathlib form was a fifth of the pass on a 29k-file repo.
    """
    text, prefix = str(path), str(root)
    if text == prefix:
        return ""
    prefix = prefix.rstrip("/\\") + os.sep
    if not text.startswith(prefix):
        return None
    return text[len(prefix) :].replace(os.sep, "/")


def _corpus(
    source_map: Mapping[str, bytes], dotnet_index: Any | None, repo_root: Path | None
) -> Iterable[tuple[str, bytes]]:
    """Every file a C# type can be named from, as ``(repo path, bytes)``.

    The source map first. Then the ``.cs`` / ``.vb`` files the .NET index
    walked but ingestion did not read, read from disk: that is where the
    generated ``*.Designer.cs`` files are, and they are the only place a
    WinForms control is ever named.
    """
    yield from ((p, b) for p, b in source_map.items() if p.endswith(_SCANNED_SUFFIXES))
    if dotnet_index is not None and repo_root is not None:
        yield from _unread_project_files(source_map, dotnet_index)


def _unread_project_files(
    source_map: Mapping[str, bytes], dotnet_index: Any
) -> Iterable[tuple[str, bytes]]:
    """``.cs`` / ``.vb`` files the .NET index walked and ingestion skipped."""
    index_root = Path(dotnet_index.repo_path)
    for rel in (_relative(p, index_root) for p in dotnet_index.file_to_project):
        blob = None if rel is None or rel in source_map else _read(index_root, rel)
        if blob is not None:
            yield rel, blob


def _read(root: Path, rel: str) -> bytes | None:
    try:
        return (root / rel).read_bytes()
    except OSError:
        return None


def _declared_names(graph: Any, path: str, blob: bytes | None) -> tuple[set[bytes], set[bytes]]:
    """``(type names, extension method names)`` *path* declares."""
    types: set[bytes] = set()
    extensions: set[bytes] = set()
    for data in _defined_symbols(graph, path):
        name = (data.get("name") or "").encode("ascii", "ignore")
        if data.get("kind") in _TYPE_KINDS:
            types.add(name)
        elif _is_extension_method(data):
            extensions.add(name)
    if blob and b"delegate" in blob:
        types.update(m.group(1) for m in _DELEGATE_DECL.finditer(_code_only(blob)))
    types.update(*map(_short_names, list(types)))
    types.discard(b"")
    extensions.discard(b"")
    return types, extensions


def _short_names(name: bytes) -> list[bytes]:
    """*name* without an ending its uses may leave off."""
    return [name[: -len(ending)] for ending in _DROPPED_ENDINGS if name.endswith(ending)]


def _view_components(blob: bytes) -> set[bytes]:
    """The view components a view invokes, by call or ``<vc:my-menu>`` tag, as ``MyMenu``."""
    names = set(_VIEW_COMPONENT_CALL.findall(blob))
    for tag in _VIEW_COMPONENT_TAG.findall(blob):
        names.add(b"".join(part.capitalize() for part in tag.split(b"-")))
    return names


def _component_names(path: str, blob: bytes) -> set[bytes]:
    """The class names a view component reference in *path* can mean.

    A view's call or ``<vc:pager>`` tag names a view component, which MVC
    finds as ``PagerViewComponent`` or as a class ``Pager`` deriving
    ``ViewComponent``. A string literal in code may name anything, so it
    counts only with the ending. Ceiling: a tag matches a same-named class
    that is no view component, which only hides a finding.
    """
    if path.endswith(VIEW_SUFFIXES):
        return {form for name in _view_components(blob) for form in (name, name + _VIEW_COMPONENT)}
    if path.endswith((".cs", ".vb")) and b'"' in blob:
        return {name + _VIEW_COMPONENT for name in _STRING_WORD.findall(blob)}
    return set()


def _written_names(path: str, blob: bytes) -> set[bytes]:
    """Every identifier *blob* writes, XAML's ``{local:Text}`` as ``TextExtension`` too.

    View components are read apart, by :func:`_view_components`.
    """
    names = set(_IDENT.findall(blob))
    if path.endswith(_MARKUP_SUFFIXES):
        names.update(name + b"Extension" for name in _MARKUP_EXTENSION.findall(blob))
    return names


def _defined_symbols(graph: Any, path: str) -> Iterable[dict]:
    for _, symbol, edge in graph.out_edges(path, data=True):
        if edge.get("edge_type") == "defines":
            yield graph.nodes.get(symbol, {})


def _is_extension_method(data: dict) -> bool:
    if data.get("kind") != "method":
        return False
    # A static extension member has no ``this`` parameter; its receiver is
    # recorded beside the signature instead.
    return bool(_THIS_PARAM.search(data.get("signature") or "")) or bool(
        data.get("extension_receiver")
    )


def _is_assembly_level(blob: bytes | None, declares_types: bool) -> bool:
    """Whether *blob* acts on its whole assembly, so it is never dead."""
    if blob is None:
        return False
    if _ASSEMBLY_EFFECT.search(blob):
        return True
    return not declares_types and _ASSEMBLY_LEVEL.search(blob) is not None


def _candidates(graph: Any) -> list[str]:
    """Non-test ``.cs`` file nodes nothing imports: the files this pass judges."""
    return [path for path, data in graph.nodes(data=True) if _is_candidate(graph, path, data)]


def _is_candidate(graph: Any, path: Any, data: dict) -> bool:
    if not (isinstance(path, str) and path.endswith(CSHARP_SUFFIX)):
        return False
    if data.get("node_type", "file") != "file" or data.get("is_test", False):
        return False
    return not has_dependency_importer(graph, path) and not never_flag_match(path)


def build_csharp_named_files(
    graph: Any,
    source_map: Mapping[str, bytes],
    *,
    dotnet_index: Any | None = None,
    repo_root: Path | None = None,
    discovered: AbstractSet[tuple[str, str]] = frozenset(),
) -> frozenset[str]:
    """The C# files with no importer that something names.

    One pass over the scanned corpus, collecting only the names some candidate
    declares, so the cost is linear in source size whatever the candidate
    count. With no .NET index the scope is the whole repository, which is the
    wider and therefore safer rescue. *discovered* is
    :func:`scanned_implementations`: their files count as named.
    """
    candidates = _candidates(graph)
    if not source_map and dotnet_index is None:
        # Nothing to read, so nothing was checked: unchecked is reachable, the
        # answer ``ReachabilityRescues`` gives a caller with no source at all.
        return frozenset(candidates)
    names = _NameIndex(_ProjectScopes(dotnet_index))
    assembly_level: set[str] = set()
    for path in candidates:
        blob = source_map.get(path)
        if blob is None and repo_root is not None:
            blob = _read(repo_root, path)
        types, extensions = _declared_names(graph, path, blob)
        if _is_assembly_level(blob, bool(types)):
            assembly_level.add(path)
            continue
        names.add(path, {name: path for name in types}, {name: path for name in extensions})
    names.scan_corpus(graph, source_map, dotnet_index, repo_root)
    found = {path for path, _name in discovered}
    return frozenset(assembly_level | names.named | found.intersection(candidates))


def build_csharp_named_types(
    graph: Any,
    source_map: Mapping[str, bytes],
    wanted: Mapping[str, AbstractSet[str]],
    *,
    dotnet_index: Any | None = None,
    repo_root: Path | None = None,
    discovered: AbstractSet[tuple[str, str]] = frozenset(),
) -> frozenset[tuple[str, str]]:
    """The ``(path, name)`` pairs of *wanted* that another file in scope names.

    The symbol-level form of :func:`build_csharp_named_files`, with the same
    scope and the same rules, asked of one top-level type at a time: *wanted*
    maps a ``.cs`` file to the public types the unused-export pass would
    report there. A holder class counts as named when one of its extension
    methods is invoked as a member, and a *discovered* class
    (:func:`scanned_implementations`) is named by the runtime. With no source
    at all nothing is named, which leaves every finding as it was before this
    pass.
    """
    if not source_map and dotnet_index is None:
        return frozenset()
    names = _NameIndex(_ProjectScopes(dotnet_index))
    for path, group in wanted.items():
        extensions = {
            method: (path, holder)
            for method, holder in _extension_holders(graph, path)
            if holder in group
        }
        types = {name.encode("ascii", "ignore"): (path, name) for name in group}
        types.update(
            (short, owner) for token, owner in list(types.items()) for short in _short_names(token)
        )
        names.add(path, types, extensions)
    names.scan_corpus(graph, source_map, dotnet_index, repo_root)
    found = {pair for pair in discovered if pair[1] in wanted.get(pair[0], ())}
    return frozenset(names.named | found)


def _attributes(data: dict) -> set[str]:
    """``Export`` for ``[System.ComponentModel.Composition.Export(typeof(I))]``."""
    return attribute_names(data.get("decorators") or ())


def _com_visible(data: dict) -> bool:
    """Whether a leading attribute list marks the type ``[ComVisible(true)]``."""
    return any(
        not _NON_TYPE_TARGET.match(str(text)) and _COM_VISIBLE.search(str(text))
        for text in data.get("decorators") or ()
    )


def _heritage_names(graph: Any, parsed_files: Mapping[str, Any]) -> dict[tuple[str, str], set[str]]:
    """``{(file, type name): its base type names}`` for C# types.

    Read from the parsed relations as well as the graph's heritage edges: the
    resolver leaves a generic base (``IRemoteMetadataProvider<Episode,
    EpisodeInfo>``) unresolved when the name has generic and plain
    declarations, and that is exactly the plugin interface shape.
    """
    out: dict[tuple[str, str], set[str]] = {}
    for path, parsed in parsed_files.items():
        if path.endswith(CSHARP_SUFFIX):
            for rel in getattr(parsed, "heritage", ()) or ():
                out.setdefault((path, rel.child_name), set()).add(bare_type_name(rel.parent_name))
    for child, parent, edge in graph.edges(data=True):
        if edge.get("edge_type") not in _HERITAGE_EDGE_TYPES:
            continue
        data = graph.nodes.get(child, {})
        if data.get("language") == "csharp" and data.get("name"):
            name = graph.nodes.get(parent, {}).get("name")
            if name:
                out.setdefault((data.get("file_path") or "", data["name"]), set()).add(name)
    return out


def _class_key(data: dict) -> tuple[str, str]:
    return (data.get("file_path") or "", data.get("name") or "")


def _is_concrete_class(data: dict) -> bool:
    return data.get("kind") in ("class", "record") and not {"abstract", "static"} & set(
        data.get("modifiers") or ()
    )


def _csharp_types(graph: Any) -> Iterable[dict]:
    """Every C# type symbol in the graph."""
    for _node, data in graph.nodes(data=True):
        if (
            data.get("node_type") == "symbol"
            and data.get("language") == "csharp"
            and data.get("kind") in _TYPE_KINDS
        ):
            yield data


def _reaches_base(
    key: tuple[str, str],
    heritage: Mapping[tuple[str, str], set[str]],
    by_name: Mapping[str, set[str]],
    bases: AbstractSet[str],
) -> bool:
    """Whether the class *key* inherits from one of *bases*, at any depth.

    The first hop is the class's own declaration; above it the walk is by
    simple name.
    """
    seen = set(heritage.get(key, ()))
    stack = list(seen)
    while stack and not seen & bases:
        for parent in by_name.get(stack.pop(), ()):
            if parent not in seen:
                seen.add(parent)
                stack.append(parent)
    return bool(seen & bases)


class Discovered(NamedTuple):
    """What the runtime finds without its name being written."""

    #: ``(file, type)`` of each type found.
    types: frozenset[tuple[str, str]]
    #: Every attribute a scan reads, inert ones too: ``Obsolete`` for ``ObsoleteAttribute``.
    attributes: frozenset[str]


def scanned_implementations(
    graph: Any, source_map: Mapping[str, bytes], parsed_files: Mapping[str, Any] | None = None
) -> Discovered:
    """The C# types the runtime discovers by type or attribute.

    A class qualifies when it inherits, directly or transitively, from a type a
    scan collects (:func:`.csharp_scans.read_scans`), carries an attribute a scan
    reads, MEF ``[Export]`` or ``[ComVisible(true)]``, ends in a name an
    assembly's types are registered by, or derives from a type carrying ``[InheritedExport]``. Above the class itself
    the walk is by simple name, so same-named bases union their parents, and a
    type parameter (``GetExports<T>`` inside the host's own generic method)
    matches nothing: a wider match only widens a rescue. A library base class
    the walk meets is followed to its contract (:data:`_LIBRARY_HERITAGE`).
    """
    types = list(_csharp_types(graph))
    heritage = _heritage_names(graph, parsed_files or {})
    by_name = _parents_by_name(heritage)

    def spellings(attributes: AbstractSet[str]) -> set[str]:
        """What a class writes to carry one of *attributes* or an attribute deriving one."""
        names = set(attributes)
        for data in types if attributes else ():
            if data.get("kind") in ("class", "record") and _reaches_base(
                _class_key(data), heritage, by_name, attributes
            ):
                names.add(data.get("name") or "")
        return {name.removesuffix("Attribute") for name in names} - {""}

    scans = read_scans(graph, source_map)
    export_attr_names = spellings(_EXPORT_ATTRIBUTES)
    # ``!t.IsDefined(typeof(ObsoleteAttribute))`` looks for the other types, so reading an inert
    # one proves no use. The deletion gate still holds back what carries it.
    read_attr_names = spellings({a for a in scans.attributes if unknown_mark("csharp", [a])})
    # Reading an attribute finds it on a derived class too, unless its reader opts out.
    handed_down = spellings(_INHERITED_EXPORT_ATTRIBUTES) | read_attr_names
    # A type of the repository with a contract's name is no contract of the host's.
    bases = scans.types | (_HOST_CONTRACTS - {data.get("name") for data in types}) | {
        data.get("name") or "" for data in types if _attributes(data) & handed_down
    }
    if TAG_HELPER_CONTRACT in bases:
        export_attr_names |= _TAG_HELPER_ATTRIBUTES
    if scans.by_interface:
        bases |= _used_interfaces(types, heritage, source_map)
    classes = [data for data in types if _is_concrete_class(data)]
    # Any type, static ones too: a reader of attributes need not create it.
    marked = [d for d in types if _attributes(d) & read_attr_names]
    fragments = {d.get("name") for d in marked if "partial" in (d.get("modifiers") or ())}
    out = {_class_key(d) for d in marked} | {
        _class_key(d)
        for d in types
        if d.get("name") in fragments and "partial" in (d.get("modifiers") or ())
    }
    out |= {
        _class_key(d)
        for d in classes
        if _attributes(d) & export_attr_names
        or (d.get("name") or "").endswith(scans.suffixes)
        or _com_visible(d)
    }
    if bases:
        out.update(
            _class_key(d) for d in classes if _reaches_base(_class_key(d), heritage, by_name, bases)
        )
    read = frozenset(name.removesuffix("Attribute") for name in scans.attributes)
    return Discovered(frozenset(out), read)


def _used_interfaces(
    types: list[dict],
    heritage: Mapping[tuple[str, str], set[str]],
    source_map: Mapping[str, bytes],
) -> set[str]:
    """The repository's interfaces some code uses, not only declares or implements.

    A container registering an assembly's classes under their interfaces
    creates one only when something resolves an interface it implements. A
    file's mentions of a name beyond its declarations and the base lists of
    its types are uses: a constructor parameter, a field, a ``Resolve<IFoo>()``.
    """
    names = {data.get("name") or "" for data in types if data.get("kind") == "interface"}
    names.discard("")
    expected = _declaring_mentions(types, heritage, names)
    tokens = {name.encode("ascii", "ignore"): name for name in names}
    used: set[str] = set()
    for path, blob in source_map.items():
        if path.endswith(CSHARP_SUFFIX) and not tokens.keys().isdisjoint(_IDENT.findall(blob)):
            used.update(_mentioned_more(path, blob, tokens, expected))
    return used


def _declaring_mentions(
    types: list[dict], heritage: Mapping[tuple[str, str], set[str]], names: AbstractSet[str]
) -> Counter[tuple[str, str]]:
    """``{(file, name): count}`` of the declarations and base-list entries of *names*."""
    expected: Counter[tuple[str, str]] = Counter(
        (data.get("file_path") or "", data["name"]) for data in types if data.get("name") in names
    )
    expected.update(
        (path, parent) for (path, _child), parents in heritage.items() for parent in parents & names
    )
    return expected


def _mentioned_more(
    path: str, blob: bytes, tokens: Mapping[bytes, str], expected: Mapping[tuple[str, str], int]
) -> Iterable[str]:
    """The names of *tokens* written in *path* more often than its *expected* mentions."""
    counts = Counter(t for t in _IDENT.findall(_code_only(blob)) if t in tokens)
    return [
        tokens[token]
        for token, count in counts.items()
        if count > expected.get((path, tokens[token]), 0)
    ]


def _parents_by_name(heritage: Mapping[tuple[str, str], set[str]]) -> dict[str, set[str]]:
    """``{type name: base names}`` over every declaration, plus the library hops.

    A ``*TagHelper`` base the repository does not declare (``TextAreaTagHelper``)
    is an ASP.NET Core tag helper.
    """
    by_name: dict[str, set[str]] = {}
    for (_path, name), parents in heritage.items():
        by_name.setdefault(name, set()).update(parents)
    external = {p for parents in by_name.values() for p in parents} - by_name.keys()
    for name in external:
        if name.endswith(_TAG_HELPER_SUFFIX):
            by_name.setdefault(name, set()).add(TAG_HELPER_CONTRACT)
    for name, parents in _LIBRARY_HERITAGE.items():
        by_name.setdefault(name, set()).update(parents)
    return by_name


def _extension_holders(graph: Any, path: str) -> Iterable[tuple[bytes, str]]:
    """``(extension method name, declaring class)`` for each one *path* declares."""
    for data in _defined_symbols(graph, path):
        if _is_extension_method(data) and data.get("parent_name"):
            yield (data.get("name") or "").encode("ascii", "ignore"), data["parent_name"]


class _NameIndex:
    """Names some candidate declares, and which owners another file names.

    An owner is what a match reports back: the file for the file-level pass,
    ``(file, type)`` for the symbol-level one. Scope is always the file's.
    """

    def __init__(self, scopes: _ProjectScopes) -> None:
        self.scopes = scopes
        self.named: set[Any] = set()
        self.types: dict[bytes, list[tuple[str, Any]]] = {}
        self.extensions: dict[bytes, list[tuple[str, Any]]] = {}
        self.declarers: dict[bytes, set[str]] = {}
        self._scope: dict[str, tuple[frozenset[str], frozenset[str] | None]] = {}

    @cached_property
    def _by_lower_name(self) -> dict[bytes, list[tuple[str, Any]]]:
        """:attr:`types` keyed by lower-cased name, read once all names are added."""
        out: dict[bytes, list[tuple[str, Any]]] = {}
        for name, owners in self.types.items():
            out.setdefault(name.lower(), []).extend(owners)
        return out

    def add(self, path: str, types: Mapping[bytes, Any], extensions: Mapping[bytes, Any]) -> None:
        """Register *path*'s names, each mapped to the owner a match marks."""
        for name, owner in types.items():
            if name:
                self.types.setdefault(name, []).append((path, owner))
        for name, owner in extensions.items():
            if name:
                self.extensions.setdefault(name, []).append((path, owner))
        self._scope[path] = (_partner_paths(path) | {path}, self.scopes.seen_from(path))

    def scan_corpus(
        self,
        graph: Any,
        source_map: Mapping[str, bytes],
        dotnet_index: Any | None,
        repo_root: Path | None,
    ) -> None:
        """Mark every owner some file of the scanned corpus names."""
        if not (self.types or self.extensions):
            return
        self.declarers = _declaring_files(graph, self.types.keys())
        for path, blob in _corpus(source_map, dotnet_index, repo_root):
            self.scan(path, blob)

    def scan(self, path: str, blob: bytes) -> None:
        """Mark the owners *path* names.

        Matched on the raw bytes first and only re-matched with comments
        blanked when that would name something: blanking is the expensive
        step, and most files name no candidate at all.
        """
        project = self.scopes.project_of(path)
        found = self._claimable(path, project, blob)
        if found and path.endswith((".cs", ".vb")):
            found = self._claimable(path, project, _code_only(blob))
        elif found and path.endswith((*VIEW_SUFFIXES, *_MARKUP_SUFFIXES)):
            found = self._claimable(path, project, VIEW_COMMENT.sub(b" ", blob))
        self.named.update(found)

    def _claimable(self, path: str, project: str | None, blob: bytes) -> set[Any]:
        found: set[Any] = set()
        for token in _written_names(path, blob) & self.types.keys():
            # A file declaring the name is declaring it, not using it.
            if path not in self.declarers.get(token, ()):
                found.update(self._visible(self.types[token], path, project))
        # MVC finds a view component by name, without regard to case, in every
        # loaded assembly: a view invokes one from a module its project does
        # not reference, and code hands the name over as a string
        # (``InvokeAsync(widget.ViewComponentName)`` fed ``"CategoryWidget"``).
        for name in _component_names(path, blob):
            owners = self._by_lower_name.get(name.lower(), [])
            found.update(self._visible(owners, path, project, anywhere=True))
        if self.extensions:
            for token in set(_MEMBER.findall(blob)) & self.extensions.keys():
                found.update(self._visible(self.extensions[token], path, project))
        return found

    def _visible(
        self,
        owners: list[tuple[str, Any]],
        user: str,
        project: str | None,
        anywhere: bool = False,
    ) -> Iterable[Any]:
        for path, owner in owners:
            if owner in self.named:
                continue
            not_users, projects = self._scope[path]
            if user not in not_users and (anywhere or projects is None or project in projects):
                yield owner


def _declaring_files(graph: Any, names: Iterable[bytes]) -> dict[bytes, set[str]]:
    """Every file declaring a type called one of *names*, candidate or not."""
    wanted = set(names)
    out: dict[bytes, set[str]] = {}
    for _, data in graph.nodes(data=True):
        if data.get("kind") not in _TYPE_KINDS or data.get("node_type") != "symbol":
            continue
        name = (data.get("name") or "").encode("ascii", "ignore")
        if name in wanted and data.get("file_path"):
            out.setdefault(name, set()).add(data["file_path"])
    return out
