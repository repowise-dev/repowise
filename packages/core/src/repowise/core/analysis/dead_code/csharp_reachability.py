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
that inherits, directly or transitively, from a type passed to one of the
scanning call shapes in :func:`scanned_implementations`, or that MEF exports,
counts as named too. The shapes include the repository's own type finder (a
method that enumerates assembly types and tests each against a type it was
handed, called as ``FindClassesOfType<IConsumer>()``), the library assembly
scans of :mod:`...ingestion.framework_edges.dotnet_discovery`, and Razor's
``@addTagHelper``. A DI registration that names the implementation
(``AddScoped<IFoo, Foo>()``) needs no rule: the name rescue already sees it.
"""

from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from pathlib import Path, PurePosixPath
from typing import Any

from ...ingestion.framework_edges.dotnet_discovery import registered_bases
from .constants import never_flag_match
from .file_reachability import CSHARP_SUFFIX, has_dependency_importer

#: Sources a C# type can be named from. ``.vb`` because a mixed solution can
#: use a C# project's types; the markup forms because they name types as
#: elements, ``x:Class`` and ``x:Type`` values.
_SCANNED_SUFFIXES: tuple[str, ...] = (".cs", ".vb", ".xaml", ".axaml", ".razor", ".cshtml")

_TYPE_KINDS: frozenset[str] = frozenset({"class", "interface", "struct", "enum", "record"})

#: A string literal (kept, so a ``//`` in a URL is not a comment) or a comment.
#: Verbatim and raw strings are not lexed; a quote inside one can leave a later
#: comment on the same line unblanked, which only costs a finding.
_STRING_OR_COMMENT = re.compile(rb'("(?:\\.|[^"\\\n])*")|/\*.*?\*/|//[^\n]*', re.DOTALL)
_IDENT = re.compile(rb"[A-Za-z_][A-Za-z0-9_]*")
_MEMBER = re.compile(rb"\.\s*([A-Za-z_][A-Za-z0-9_]*)")
_ATTRIBUTE = b"Attribute"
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


#: Calls that instantiate or register every type assignable to the type they
#: name, so no source names the implementations. Deliberately explicit: the
#: jellyfin/Emby plugin host (``GetExports<T>``, ``GetExportTypes<T>``), MEF
#: (``GetExportedValues<T>``), Scrutor (``AssignableTo<T>()``,
#: ``AssignableTo(typeof(T))``) and Autofac (``AsClosedTypesOf(typeof(T<>))``).
#: Group 1 is the type's name, namespace-qualified or not.
#: The NUnit constraint ``Is.AssignableTo<T>()`` is an assertion, not a scan,
#: and FluentAssertions' ``BeAssignableTo<T>()`` never meets the word boundary.
#: A repository's own type finder is matched by :func:`_repo_scanner_call`.
_SCANNING_CALL = re.compile(
    rb"\b(?:GetExports|GetExportTypes|GetExportedValues|(?<!Is\.)AssignableTo)"
    rb"\s*<\s*([A-Za-z_][\w.]*)"
    rb"|\b(?:AsClosedTypesOf|(?<!Is\.)AssignableTo)\s*\(\s*typeof\s*\(\s*([A-Za-z_][\w.]*)"
)
#: The test of a hand-written reflection loop: ``typeof(T).IsAssignableFrom``,
#: ``t.IsAssignableTo(typeof(T))``, ``t.IsSubclassOf(typeof(T))``. It is a scan
#: only where types are enumerated (:data:`_TYPE_ENUMERATION`); elsewhere it
#: asks about one type in hand (``typeof(BaseModel).IsAssignableFrom(map.Type)``
#: in a mapping rule) and loads nothing.
_REFLECTION_TEST = re.compile(
    rb"\btypeof\s*\(\s*([A-Za-z_][\w.]*)[^()]*\)\s*\.\s*IsAssignableFrom\b"
    rb"|\b(?:IsAssignableTo|IsSubclassOf)\s*\(\s*typeof\s*\(\s*([A-Za-z_][\w.]*)"
)
_SCANNING_HINTS: tuple[bytes, ...] = (b"GetExport", b"Assignable", b"ClosedTypesOf")
#: Reading a set of types: ``assembly.GetTypes()``, ``GetExportedTypes()``, a
#: helper such as ``GetLoadableTypes()``, the ``DefinedTypes`` property, or a
#: collection handed in (``Type[]``, ``IEnumerable<Type>``).
_TYPE_ENUMERATION = re.compile(
    rb"\b(?:Get\w*Types|DefinedTypes|ExportedTypes)\b|\bType\s*(?:\[\s*\]|>)"
)
#: A method body that enumerates an assembly's types and tests each against a
#: type it was handed is a type finder: ``FindClassesOfType<T>()``,
#: ``GetImplementations(typeof(T))``. Its callers name the scanned type. This is
#: the assignability test of such a body, on a type the method did not spell
#: out: a variable (``assignTypeFrom.IsAssignableFrom(t)``,
#: ``t.IsSubclassOf(baseType)``) or a type parameter (``typeof(T)``, group 1).
_PARAMETRIC_ASSIGNABILITY = re.compile(
    rb"(?:\btypeof\s*\(\s*([A-Za-z_]\w*)\s*\)|\b(?!typeof\b)[A-Za-z_]\w*)\s*\.\s*IsAssignableFrom\b"
    rb"|\b(?:IsAssignableTo|IsSubclassOf)\s*\(\s*(?:typeof\s*\(\s*([A-Za-z_]\w*)\s*\)|(?!typeof\b)\w)"
)
#: ``@addTagHelper *, Assembly`` in a Razor view loads every tag helper of that
#: assembly. The ASP.NET Core assemblies ship their own, so naming one of them
#: says nothing about the repository's classes, and a directive naming one
#: class is an ordinary use of its name.
_TAG_HELPER_SCAN = re.compile(
    rb"^[ \t]*@addTagHelper[ \t]+[^\n,]*\*[^\n,]*,[ \t]*(?!Microsoft\.)\w", re.MULTILINE
)
_RAZOR_SUFFIXES: tuple[str, ...] = (".cshtml", ".razor")
#: Library base classes and the contract each implements, so a class deriving
#: one is found by a scan for the contract: FluentValidation, FluentMigrator.
_LIBRARY_HERITAGE: Mapping[str, frozenset[str]] = {
    "AbstractValidator": frozenset({"IValidator"}),
    "Migration": frozenset({"MigrationBase"}),
    "ForwardOnlyMigration": frozenset({"MigrationBase"}),
    "AutoReversingMigration": frozenset({"MigrationBase"}),
    "MigrationBase": frozenset({"IMigration"}),
}
#: Every ASP.NET Core tag helper class is named ``*TagHelper`` and implements
#: this contract (see :func:`_parents_by_name`).
_TAG_HELPER_SUFFIX = "TagHelper"
_TAG_HELPER_CONTRACT = "ITagHelper"
#: The attribute that says which element a tag helper rewrites. It marks one
#: whose heritage does not (``LabelTagHelper : Microsoft...LabelTagHelper``
#: reads as a class deriving itself).
_TAG_HELPER_ATTRIBUTES: frozenset[str] = frozenset(
    {"HtmlTargetElement", "HtmlTargetElementAttribute"}
)
#: The type's own name at the head of a type argument: ``Ns.IFoo`` of ``Ns.IFoo<A>``.
_TYPE_NAME = re.compile(r"\s*([A-Za-z_][\w.]*)")
#: Framework types nearly any class is assignable to. A scan over one of them
#: (``typeof(IDisposable).IsAssignableFrom`` in a cleanup loop) says nothing
#: about which plugin types a host loads, and would rescue every implementer
#: in the repository. Any ``System.``-qualified name is skipped too.
_UNSCANNED_TYPES: frozenset[str] = frozenset(
    {
        "IDisposable",
        "IAsyncDisposable",
        "IComparable",
        "IEquatable",
        "IEnumerable",
        "ICloneable",
        "Exception",
        "Attribute",
        "object",
        "Object",
        "Task",
        "Stream",
        "ValueType",
    }
)
#: MEF attributes: ``[Export]`` on a class exports it, ``[InheritedExport]`` on
#: a base type exports every type deriving from it.
_EXPORT_ATTRIBUTES: frozenset[str] = frozenset({"Export", "ExportAttribute"})
_INHERITED_EXPORT_ATTRIBUTES: frozenset[str] = frozenset(
    {"InheritedExport", "InheritedExportAttribute"}
)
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
    # ``[NotNullWhen(...)]`` names ``NotNullWhenAttribute``.
    types.update(name[: -len(_ATTRIBUTE)] for name in list(types) if name.endswith(_ATTRIBUTE))
    types.discard(b"")
    extensions.discard(b"")
    return types, extensions


def _defined_symbols(graph: Any, path: str) -> Iterable[dict]:
    for _, symbol, edge in graph.out_edges(path, data=True):
        if edge.get("edge_type") == "defines":
            yield graph.nodes.get(symbol, {})


def _is_extension_method(data: dict) -> bool:
    return data.get("kind") == "method" and bool(_THIS_PARAM.search(data.get("signature") or ""))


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
        # ``[NotNullWhen(...)]`` names ``NotNullWhenAttribute``.
        types.update(
            (token[: -len(_ATTRIBUTE)], owner)
            for token, owner in list(types.items())
            if token.endswith(_ATTRIBUTE)
        )
        names.add(path, types, extensions)
    names.scan_corpus(graph, source_map, dotnet_index, repo_root)
    found = {pair for pair in discovered if pair[1] in wanted.get(pair[0], ())}
    return frozenset(names.named | found)


def _attribute_bases(data: dict) -> set[str]:
    """``Export`` for ``[System.ComponentModel.Composition.Export(typeof(I))]``."""
    return {
        str(text).split("(", 1)[0].strip().rsplit(".", 1)[-1]
        for text in data.get("decorators") or ()
    }


def _simple_type_name(name: str) -> str:
    """``IFoo`` for ``Ns.IFoo<A, B>``: generic arguments and namespace dropped."""
    return name.split("<", 1)[0].strip().rsplit(".", 1)[-1]


def _scanned_type_names(graph: Any, source_map: Mapping[str, bytes]) -> set[str]:
    """Simple names of the types a scanning call shape collects implementations of.

    The call shapes are :data:`_SCANNING_CALL`, a reflection loop
    (:data:`_REFLECTION_TEST`), a call to one of the repository's own type finders (:func:`_repo_scanner_call`), a library
    assembly registration (:func:`registered_bases`), and ``@addTagHelper`` in a
    Razor view, which collects ``ITagHelper``. Test files are not read: a test
    that scans an assembly checks the host, it does not load plugins.
    """
    sources = [
        (path, blob)
        for path, blob in source_map.items()
        if path.endswith((CSHARP_SUFFIX, *_RAZOR_SUFFIXES))
        and not graph.nodes.get(path, {}).get("is_test", False)
    ]
    finder_call = _repo_scanner_call(graph, sources)
    names: set[str] = set()
    for path, blob in sources:
        if path.endswith(_RAZOR_SUFFIXES):
            if b"@addTagHelper" in blob and _TAG_HELPER_SCAN.search(blob):
                names.add(_TAG_HELPER_CONTRACT)
            continue
        names |= _called_scans(blob, finder_call)
    return names


def _called_scans(blob: bytes, finder_call: re.Pattern[bytes] | None) -> set[str]:
    """The scanned type names one C# file's calls name."""
    names = set(registered_bases(blob.decode("utf-8", "ignore")))
    calls = _scan_calls(blob, finder_call)
    code = _code_only(blob) if calls else b""
    for raw in (raw for call in calls for raw in _named_types(call, code)):
        name = _simple_type_name(raw)
        if not raw.startswith("System.") and name not in _UNSCANNED_TYPES:
            names.add(name)
    return names


def _scan_calls(blob: bytes, finder_call: re.Pattern[bytes] | None) -> list[re.Pattern[bytes]]:
    """The scanning call shapes worth matching in *blob*, read before its comments are blanked."""
    calls = [_SCANNING_CALL] if any(h in blob for h in _SCANNING_HINTS) else []
    if finder_call is not None and finder_call.search(blob):
        calls.append(finder_call)
    if _TYPE_ENUMERATION.search(blob) and _REFLECTION_TEST.search(blob):
        calls.append(_REFLECTION_TEST)
    return calls


def _named_types(call: re.Pattern[bytes], code: bytes) -> Iterable[str]:
    """Every type name the matches of *call* in *code* pass, namespace kept."""
    groups = (group for match in call.finditer(code) for group in match.groups() if group)
    for part in b",".join(groups).decode("utf-8", "ignore").split(","):
        if name := _TYPE_NAME.match(part):
            yield name.group(1)


def _repo_scanner_call(graph: Any, sources: list[tuple[str, bytes]]) -> re.Pattern[bytes] | None:
    """A call to one of the repository's own type finders, or None when it has none.

    A finder is a method whose body enumerates types and tests each against a
    type it was handed, or one that hands its own type parameter to a finder
    (``CacheServices<T>()`` calling ``GetInstances<T>()``), at any depth.
    """
    names = {
        data["name"]
        for path, blob in sources
        if _TYPE_ENUMERATION.search(blob) and _PARAMETRIC_ASSIGNABILITY.search(blob)
        for data, body in _method_bodies(graph, path, blob)
        if _is_type_finder(data["name"], body)
    }
    fresh = names
    while fresh:
        call = _finder_call(fresh)
        fresh = {
            data["name"]
            for path, blob in sources
            if call.search(blob)
            for data, body in _method_bodies(graph, path, blob)
            if _type_parameters(data["name"], body).intersection(_named_types(call, body))
        } - names
        names |= fresh
    return _finder_call(names) if names else None


def _finder_call(names: AbstractSet[str]) -> re.Pattern[bytes]:
    """``Find<T>()`` and ``Find(typeof(T))`` for each of *names*, the types in a group.

    By method name, so every overload and the interface a finder is called
    through count. All of a call's type arguments are read: which of them the
    finder scans for is not tracked, and a wider match only widens a rescue.
    """
    alternatives = b"|".join(re.escape(name.encode()) for name in sorted(names))
    return re.compile(
        rb"\b(?:" + alternatives + rb")\s*(?:<([^()<>;]*(?:<[^()<>;]*>[^()<>;]*)*)>\s*\("
        rb"|\(\s*typeof\s*\(\s*([A-Za-z_][\w.]*))"
    )


def _method_bodies(graph: Any, path: str, blob: bytes) -> Iterable[tuple[dict, bytes]]:
    """Each method *path* defines with its own source, comments blanked.

    Cut by line before blanking, which joins the lines of a block comment.
    """
    lines = blob.split(b"\n")
    for data in _defined_symbols(graph, path):
        if data.get("kind") == "method" and data.get("name"):
            start, end = data.get("start_line") or 0, data.get("end_line") or 0
            yield data, _code_only(b"\n".join(lines[max(start - 1, 0) : end]))


def _is_type_finder(name: str, body: bytes) -> bool:
    """Whether the method *name* enumerates types and tests them against one it was handed."""
    if not _TYPE_ENUMERATION.search(body):
        return False
    type_params = _type_parameters(name, body)
    for match in _PARAMETRIC_ASSIGNABILITY.finditer(body):
        spelled = (match.group(1) or match.group(2) or b"").decode("ascii", "ignore")
        if not spelled or spelled in type_params:
            return True
    return False


def _type_parameters(name: str, body: bytes) -> frozenset[str]:
    """``{"T"}`` for a method declared ``IEnumerable<Type> Find<T>(bool only)``."""
    match = re.search(rb"\b" + re.escape(name.encode()) + rb"\s*<([^<>()]*)>\s*\(", body)
    if match is None:
        return frozenset()
    return frozenset(part.strip().decode("ascii", "ignore") for part in match.group(1).split(b","))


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
                out.setdefault((path, rel.child_name), set()).add(
                    _simple_type_name(rel.parent_name)
                )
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


def scanned_implementations(
    graph: Any, source_map: Mapping[str, bytes], parsed_files: Mapping[str, Any] | None = None
) -> frozenset[tuple[str, str]]:
    """``(file, class)`` for each concrete C# class the runtime discovers by type.

    A class qualifies when it inherits, directly or transitively, from a type a
    scanning call names (:data:`_SCANNING_CALL`), carries MEF ``[Export]``, or
    derives from a type carrying ``[InheritedExport]``. Above the class itself
    the walk is by simple name, so same-named bases union their parents, and a
    type parameter (``GetExports<T>`` inside the host's own generic method)
    matches nothing: a wider match only widens a rescue. A library base class
    the walk meets is followed to its contract (:data:`_LIBRARY_HERITAGE`).
    """
    types = list(_csharp_types(graph))
    heritage = _heritage_names(graph, parsed_files or {})
    by_name = _parents_by_name(heritage)

    export_attr_names = set(_EXPORT_ATTRIBUTES)
    inherited_export_attr_names = set(_INHERITED_EXPORT_ATTRIBUTES)
    for data in types:
        name = data.get("name")
        if not name or data.get("kind") not in ("class", "record"):
            continue
        key = _class_key(data)
        if _reaches_base(key, heritage, by_name, _EXPORT_ATTRIBUTES):
            export_attr_names.add(name)
            if name.endswith("Attribute"):
                export_attr_names.add(name[: -len("Attribute")])
        if _reaches_base(key, heritage, by_name, _INHERITED_EXPORT_ATTRIBUTES):
            inherited_export_attr_names.add(name)
            if name.endswith("Attribute"):
                inherited_export_attr_names.add(name[: -len("Attribute")])

    bases = _scanned_type_names(graph, source_map) | {
        data.get("name") or ""
        for data in types
        if _attribute_bases(data) & inherited_export_attr_names
    }
    if _TAG_HELPER_CONTRACT in bases:
        export_attr_names |= _TAG_HELPER_ATTRIBUTES
    classes = [data for data in types if _is_concrete_class(data)]
    out = {_class_key(d) for d in classes if _attribute_bases(d) & export_attr_names}
    if not bases:
        return frozenset(out)
    out.update(
        _class_key(d) for d in classes if _reaches_base(_class_key(d), heritage, by_name, bases)
    )
    return frozenset(out)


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
            by_name.setdefault(name, set()).add(_TAG_HELPER_CONTRACT)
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
        self.named.update(found)

    def _claimable(self, path: str, project: str | None, blob: bytes) -> set[Any]:
        found: set[Any] = set()
        for token in set(_IDENT.findall(blob)) & self.types.keys():
            # A file declaring the name is declaring it, not using it.
            if path not in self.declarers.get(token, ()):
                found.update(self._visible(self.types[token], path, project))
        if self.extensions:
            for token in set(_MEMBER.findall(blob)) & self.extensions.keys():
                found.update(self._visible(self.extensions[token], path, project))
        return found

    def _visible(
        self, owners: list[tuple[str, Any]], user: str, project: str | None
    ) -> Iterable[Any]:
        for path, owner in owners:
            if owner in self.named:
                continue
            not_users, projects = self._scope[path]
            if user not in not_users and (projects is None or project in projects):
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
