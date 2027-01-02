"""C# same-namespace + global-using implicit reference resolution.

Background
----------
C# needs no ``using`` directive for types declared in the same namespace —
``class RetryPolicy : PolicyBase`` compiles with zero usings when
``PolicyBase`` lives in a sibling file of the same namespace. On top of
that, C# 10 ``global using`` directives and MSBuild ``<Using Include>``
items make whole namespaces visible to every file of a project, so test
projects routinely contain *no* per-file usings at all. Both cases
produce **no edge at all** under plain import resolution, which makes the
most cohesive parts of a C# codebase (and entire xunit suites) read as
disconnected orphans.

This is the C# binding of the shared implicit-scope scan
(:mod:`.scope_scan`). It hands over two scopes in C# lookup order — the file's
own namespace(s) first, then the project's global usings — and owns the
namespace index; that module owns the identifier scan and the edge emission.

For each C# file A, every capitalized identifier in A's source is checked
against the types declared in A's *candidate namespaces*: first A's own
declared namespace(s) (closest scope wins, per C# lookup rules), then the
project's global-using namespaces that exist locally in the repo. An edge
A → B is emitted only when ALL of:

- the identifier names a type declared in exactly **one** file of the
  candidate namespace tier (ambiguous names — declared in two or more
  files — produce no edge to anyone; a wrong edge is worse than a
  missing one);
- B is not A itself, and the type is not also declared in A;
- the identifier is not a ubiquitous BCL type name (``String``,
  ``Task``, … — overwhelmingly stdlib references);
- the identifier is not the target of a ``using Alias = …`` directive
  in A (the alias shadows it);
- for the global-using tier only: the identifier is not declared in a
  namespace A explicitly ``using``s (the explicit using already resolved
  through the normal import path and wins);
- no edge A → B already exists (a real import wins).

C# members are PascalCase, so a method sharing a sibling type's name can
match — accepted: the ambiguity guard plus locally-declared-types-only
lookup keeps the false-positive surface small, and such name collisions
usually indicate real coupling (``Policy.Retry()`` ↔ ``Retry``).

Emitted edges are ``imports`` edges carrying
``hint_source="same_namespace"`` (own namespace) or
``hint_source="global_using"`` (project-wide usings) so density metrics
count them separately and any false positive is diagnosable. A file named
only in comments (``<see cref="Point"/>``) is linked with ``"doc_comment"``,
which keeps it reachable but out of cycle detection.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from ..cohesion import SAME_NAMESPACE_HINT
from ..resolvers.dotnet.namespace_map import (
    STRING_OR_COMMENT_PATTERN,
    declared_namespaces,
    enclosing_namespaces,
    namespace_positions,
    scan_type_declarations,
)
from ..resolvers.dotnet.type_catalog import with_enclosing
from ..type_names import dotted_type_segments
from .scope_scan import FileScope, ScopeTier, add_hint_edges, emit_scope_edges, in_comments

if TYPE_CHECKING:
    import networkx as nx

    from ..resolvers.dotnet.index import DotNetProjectIndex

# ``using Foo.Bar;`` / ``global using Foo.Bar;`` — namespace usings.
_USING_NS_RE = re.compile(
    r"^[^\S\n]*(?:global\s+)?using\s+(?:static\s+)?([A-Za-z_][\w.]*)\s*;", re.MULTILINE
)

# ``using Alias = Foo.Bar.Baz;`` — the alias name shadows bare identifiers.
_USING_ALIAS_RE = re.compile(
    r"^[^\S\n]*(?:global\s+)?using\s+([A-Za-z_]\w*)\s*=", re.MULTILINE
)

# Ubiquitous BCL type names — references are overwhelmingly stdlib, so a
# local type sharing the name never gets a same-namespace hint edge.
_BCL_COMMON_TYPES = frozenset({
    "String", "Object", "Boolean", "Byte", "SByte", "Char", "Decimal",
    "Double", "Single", "Int16", "Int32", "Int64", "UInt16", "UInt32",
    "UInt64", "IntPtr", "UIntPtr", "Void", "Type", "Array", "Enum",
    "Delegate", "Attribute", "Exception", "ArgumentException",
    "ArgumentNullException", "ArgumentOutOfRangeException",
    "InvalidOperationException", "NotSupportedException",
    "NotImplementedException", "NullReferenceException",
    "OperationCanceledException", "TimeoutException", "AggregateException",
    "ObjectDisposedException", "FormatException", "OverflowException",
    "EventArgs", "EventHandler", "Action", "Func", "Predicate",
    "Comparison", "Converter", "Tuple", "ValueTuple", "Nullable", "Lazy",
    "WeakReference", "GC", "Console", "Convert", "Math", "Random",
    "DateTime", "DateTimeOffset", "TimeSpan", "DateOnly", "TimeOnly",
    "Guid", "Uri", "Version", "Environment", "Activator", "Buffer",
    "BitConverter", "StringBuilder", "StringComparer", "StringComparison",
    "Encoding", "Regex", "Match", "Group", "Capture",
    "List", "Dictionary", "HashSet", "SortedSet", "SortedList",
    "SortedDictionary", "Queue", "Stack", "LinkedList", "KeyValuePair",
    "IEnumerable", "IEnumerator", "ICollection", "IList", "IDictionary",
    "IReadOnlyList", "IReadOnlyCollection", "IReadOnlyDictionary",
    "ISet", "IQueryable", "IGrouping", "ILookup", "IComparer",
    "IEqualityComparer", "IComparable", "IEquatable", "IDisposable",
    "IAsyncDisposable", "IFormattable", "ICloneable", "IServiceProvider",
    "Task", "ValueTask", "CancellationToken", "CancellationTokenSource",
    "Thread", "ThreadPool", "Monitor", "Mutex", "SemaphoreSlim",
    "Interlocked", "Volatile", "SpinLock", "TaskCompletionSource",
    "ConcurrentDictionary", "ConcurrentQueue", "ConcurrentStack",
    "ConcurrentBag", "BlockingCollection",
    "Stream", "MemoryStream", "FileStream", "StreamReader", "StreamWriter",
    "TextReader", "TextWriter", "BinaryReader", "BinaryWriter", "File",
    "Directory", "Path", "FileInfo", "DirectoryInfo",
    "Span", "ReadOnlySpan", "Memory", "ReadOnlyMemory", "ArraySegment",
    "Range", "Index", "Enumerable", "Linq",
    "HttpClient", "HttpRequestMessage", "HttpResponseMessage",
    "HttpMethod", "HttpStatusCode", "HttpContent", "StringContent",
    "Debug", "Trace", "Debugger", "Stopwatch", "Process",
    "CultureInfo", "Comparer", "EqualityComparer", "Expression",
    "MethodInfo", "PropertyInfo", "FieldInfo", "ParameterInfo",
    "Assembly", "AssemblyName", "BindingFlags",
    "ObsoleteAttribute", "FlagsAttribute", "SerializableAttribute",
    "ThreadStaticAttribute", "CallerMemberNameAttribute", "Obsolete",
    "Flags", "Serializable", "CLSCompliant", "InternalsVisibleTo",
})

_GLOBAL_USING_HINT = "global_using"

#: Edge hint for the file's explicit ``using Foo.Bar;`` namespaces — the tier
#: between the own-namespace and global-using scopes.
_EXPLICIT_USING_HINT = "explicit_using"

#: Edge hint for a dotted name (``Ns.Type``) bound through the namespaces
#: around it. A real dependency, not co-membership, so not a cohesion hint.
_QUALIFIED_HINT = "qualified_name"

#: A dotted name that is not the tail of a member access or of an alias
#: (``x.A.B``, ``Alias::A.B``): ``Ns.Type``, ``global::Ns.Type``, with any
#: member read after it (``Ns.Type.Value``).
#: A ``namespace X.Y`` declaration or a plain ``using X.Y;`` line: it names a
#: namespace, never a type, though its prefix may be both. ``using static`` and
#: an alias do name a type, so they still bind.
_DIRECTIVE_RE = re.compile(
    r"^[ \t]*(?:namespace|(?:global[ \t]+)?using)[ \t]+[\w.]+[ \t]*[;{\r\n]", re.MULTILINE
)

#: The ``static`` keyword of a ``using static`` directive.
_USING_STATIC_RE = re.compile(r"\busing\s+static\s")

_STRING_OR_COMMENT_RE = re.compile(STRING_OR_COMMENT_PATTERN, re.DOTALL)

_QUALIFIED_RE = re.compile(r"(?<![\w.:])(global::)?([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+)")


def build_namespace_type_index(
    cs_texts: dict[str, str],
) -> tuple[dict[str, dict[str, list[str]]], dict[str, dict[str, list[str]]]]:
    """Build ``namespace → {type_name: [declaring rel paths]}`` from source,
    once with every type and once with the top-level ones only.

    Reuses the dotnet resolver's declaration scanner so the type shapes
    (file-scoped namespaces, modifier soup, records) match the namespace
    map used by import resolution. A nested type is a member of its outer
    type, not of the namespace, which is what a dotted name is walked by.
    """
    ns_types: dict[str, dict[str, list[str]]] = {}
    top_level: dict[str, dict[str, list[str]]] = {}
    for path in sorted(cs_texts):
        for decl in scan_type_declarations(cs_texts[path]):
            _index(ns_types, decl.namespace, decl.name, path)
            if decl.qualified == decl.name:
                _index(top_level, decl.namespace, decl.name, path)
    return ns_types, top_level


def _index(index: dict[str, dict[str, list[str]]], namespace: str, name: str, path: str) -> None:
    files = index.setdefault(namespace, {}).setdefault(name, [])
    if path not in files:
        files.append(path)


class _FileUsings(NamedTuple):
    """The namespaces one file sees names of, besides its own namespace's.

    Only namespaces the repository declares types in are kept: a NuGet
    namespace has no declaring file.
    """

    own: list[str]
    #: ``using Foo.Bar;`` in the file (not ``global using``).
    explicit: list[str]
    #: Project-wide usings: ``global using`` files, csproj ``<Using>`` items
    #: and the SDK's implicit set.
    project: list[str]
    #: ``using Alias = ...;`` names.
    aliases: frozenset[str]


class _Imports(NamedTuple):
    """The names one level's directives bring in: used namespaces and aliases."""

    namespaces: tuple[str, ...] = ()
    aliases: frozenset[str] = frozenset()


def _imports_by_block(code: str, starts: list[int], project: list[str]) -> list[_Imports]:
    """The directives of *code* per namespace declaration: index 0 holds the
    file's own (before its first declaration) with the project's usings, index
    ``i`` those written after the ``i``-th declaration and before the next."""
    found: list[tuple[list[str], set[str]]] = [([*project], set())]
    found += [([], set()) for _ in starts]
    for m in _USING_NS_RE.finditer(code):
        if not _USING_STATIC_RE.search(m.group(0)):
            found[bisect_right(starts, m.start())][0].append(m.group(1))
    for m in _USING_ALIAS_RE.finditer(code):
        found[bisect_right(starts, m.start())][1].add(m.group(1))
    return [_Imports(tuple(n), frozenset(a)) for n, a in found]


class _QualifiedNames:
    """Binds a dotted name to the repository type it names, as C# looks it up.

    The head of ``X.Y.Z`` written inside namespace ``A.B`` is looked up in
    ``A.B``, then ``A``, then the global namespace, and the first of those
    holding a type or a namespace called ``X`` decides. A type leaves the name
    to the bare-name scan (``Order.Create()``). A namespace is walked down the
    rest of the name to the first type it reaches, so ``Proprietary.Loader.X``
    inside ``Acme.Backends`` is ``Acme.Proprietary.Loader.X`` even when
    ``Acme.Backends`` declares an ``X`` of its own. A level's own members come
    before its directives: those inside the namespace declaration right after
    the innermost level, those of the file after the global namespace.
    Ceiling: a using of a namespace the repository does not declare is not
    seen, ``Box<int>`` is not told from ``Box`` by arity, and a member of the
    enclosing type (a ``Models`` property before ``Models.Order``) is not
    checked before the namespaces.
    """

    def __init__(self, ns_types: dict[str, dict[str, list[str]]]) -> None:
        self._types = ns_types
        self._namespaces = with_enclosing(ns for ns in ns_types if ns)

    def declarers(self, namespace: str, name: str) -> list[str]:
        return self._types.get(namespace, {}).get(name, [])

    def bind(
        self, segments: list[str], levels: list[str], top: _Imports, inner: _Imports
    ) -> tuple[str, str, int] | None:
        """``(namespace, type name, segments used)`` for the repo type *segments*
        names when looked up from *levels* (innermost first), or None.

        *top* holds the file's directives and *inner* those of the innermost
        namespace declaration."""
        head = segments[0]
        for depth, outer in enumerate(levels):
            if head in self._types.get(outer, ()):
                return None
            full = f"{outer}.{head}" if outer else head
            if full in self._namespaces:
                return self._walk(full, segments)
            if (depth == 0 and self._imports(inner, head)) or (
                not outer and self._imports(top, head)
            ):
                return None
        return None

    def _imports(self, imports: _Imports, head: str) -> bool:
        return head in imports.aliases or any(
            head in self._types.get(ns, ()) for ns in imports.namespaces
        )

    def _walk(self, namespace: str, segments: list[str]) -> tuple[str, str, int] | None:
        for used, name in enumerate(segments[1:], start=2):
            if name in self._types.get(namespace, ()):
                return namespace, name, used
            namespace = f"{namespace}.{name}"
            if namespace not in self._namespaces:
                return None
        return None


def _qualified_refs(
    path: str, text: str, names: _QualifiedNames, project: list[str]
) -> tuple[dict[str, tuple[list[str], str]], str]:
    """The files the dotted names in *text* bind to, as ``{file: (names, hint)}``,
    and *text* with each bound name, comment, ``namespace`` line and plain
    ``using`` line blanked.

    Blanking a bound name keeps the bare-name scan from reading its last
    segment as a type of the file's own scope. A name two files declare binds
    but links to neither, as in the other tiers. A type of a namespace the file
    declares keeps the same-namespace hint, so the edge stays cohesion.
    """
    code = _code_text(text)
    positions = namespace_positions(code)
    starts = [start for start, _ in positions]
    declared = {name for _, name in positions}
    imports = _imports_by_block(code, starts, project)
    found: dict[str, tuple[list[str], str]] = {}
    spans: list[tuple[int, int]] = []
    for match in _QUALIFIED_RE.finditer(code):
        if _in_directive(code, match.start()):
            continue
        segments = dotted_type_segments(match.group(2))
        at = bisect_right(starts, match.start())
        own = positions[at - 1][1] if at else ""
        if match.group(1):  # ``global::`` skips the namespaces around and the usings
            bound = names.bind(segments, [""], _Imports(), _Imports())
        else:
            inner = imports[at] if at else _Imports()
            bound = names.bind(segments, enclosing_namespaces(own), imports[0], inner)
        if bound is None:
            continue
        namespace, name, used = bound
        spans.append((match.start(2), match.start(2) + len(".".join(segments[:used]))))
        hint = SAME_NAMESPACE_HINT if namespace in declared else _QUALIFIED_HINT
        _record(found, path, names.declarers(namespace, name), name, hint)
    spans += [m.span() for m in _DIRECTIVE_RE.finditer(code)]
    spans += [m.span() for m in _comments(text)]
    return found, _blank(text, spans)


def _record(
    found: dict[str, tuple[list[str], str]], path: str, files: list[str], name: str, hint: str
) -> None:
    """Note that *path* names *name*, when one file other than *path* declares it.

    A file reached both through its own namespace and through another one is
    a real dependency, so the edge takes the qualified-name hint."""
    if len(files) != 1 or files[0] == path:
        return
    listed, seen = found.get(files[0], ([], hint))
    if name not in listed:
        listed.append(name)
    found[files[0]] = (listed, seen if seen == hint else _QUALIFIED_HINT)


def _in_directive(code: str, at: int) -> bool:
    """Whether offset *at* is the name of a ``namespace`` or plain ``using`` directive."""
    directive = _DIRECTIVE_RE.match(code, code.rfind("\n", 0, at) + 1)
    return directive is not None and at < directive.end()


def _merge_names(graph: nx.DiGraph, path: str, found: dict[str, tuple[list[str], str]]) -> None:
    """Add *found*'s names to the scan edges already there, and drop those
    targets from *found*. An edge another pass made is left as it is."""
    for target in [t for t in found if graph.has_edge(path, t)]:
        names, _ = found.pop(target)
        edge = graph[path][target]
        if edge.get("hint_source"):
            listed = edge.setdefault("imported_names", [])
            listed.extend(n for n in names if n not in listed)


def _code_text(text: str) -> str:
    """*text* with each comment and string literal blanked to spaces of its
    length. A doc comment's ``cref`` and an EF snapshot's ``"Ns.Entity"`` name
    a type without using it in code. Ceiling: an interpolated string's holes
    are blanked with it."""
    if "/" not in text and '"' not in text:
        return text
    return _STRING_OR_COMMENT_RE.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


def _comments(text: str) -> list[re.Match[str]]:
    """The comments of *text*, in order."""
    return [m for m in _STRING_OR_COMMENT_RE.finditer(text) if m.group(1) is None]


def _blank(text: str, spans: list[tuple[int, int]]) -> str:
    """*text* with each ``(start, end)`` span replaced by spaces."""
    if not spans:
        return text
    chars = list(text)
    for begin, end in spans:
        chars[begin:end] = " " * (end - begin)
    return "".join(chars)


def resolve_csharp_same_namespace_refs(
    graph: nx.DiGraph,
    dotnet_index: DotNetProjectIndex | None,
    cs_texts: dict[str, str],
    repo_path: Path | None,
    scan_paths: set[str] | None = None,
) -> int:
    """Emit same-namespace / global-using ``imports`` edges for C# files.

    *cs_texts* maps repo-relative path → source text. Dotted names
    (``Ns.Type``) are bound first, through the namespaces around them, and
    link with ``hint_source="qualified_name"`` unless a scan edge to the same
    file is there. Returns the number of edges added.
    """
    ns_types, top_level = build_namespace_type_index(cs_texts)
    qualified = _QualifiedNames(top_level)

    def _declarers(namespaces: list[str], ident: str) -> set[str]:
        declaring: set[str] = set()
        for ns in namespaces:
            declaring.update(ns_types.get(ns, {}).get(ident, ()))
        return declaring

    def usings_of(path: str, text: str) -> _FileUsings:
        own = list(dict.fromkeys(declared_namespaces(text)))
        explicit = [
            m.group(1)
            for m in _USING_NS_RE.finditer(text)
            if not m.group(0).lstrip().startswith("global") and m.group(1) in ns_types
        ]
        project: list[str] = []
        if dotnet_index is not None and repo_path is not None:
            csproj = dotnet_index.file_to_project.get((repo_path / path).resolve())
            if csproj is not None:
                project = sorted(
                    ns
                    for ns in dotnet_index.globals_for_project(csproj)
                    if ns in ns_types and ns not in own
                )
        aliases = frozenset(m.group(1) for m in _USING_ALIAS_RE.finditer(text))
        return _FileUsings(own, explicit, project, aliases)

    def plan(path: str, _text: str) -> FileScope | None:
        own_namespaces, explicit_ns, global_ns, aliases = usings[path]
        if not own_namespaces and not global_ns and not explicit_ns:
            return None

        # Types declared in namespaces this file explicitly ``using``s —
        # those resolve through the normal import path and shadow the
        # global-using tier only. An explicit using does *not* shadow the
        # file's own namespace: C# lookup gives the closest scope priority.
        explicit_types: set[str] = set()
        for ns in explicit_ns:
            explicit_types.update(ns_types.get(ns, ()))

        tiers = []
        if own_namespaces:
            tiers.append(
                ScopeTier(
                    hint=SAME_NAMESPACE_HINT,
                    lookup=lambda ident: _declarers(own_namespaces, ident),
                )
            )
        if explicit_ns:
            # A namespace ``using`` no longer imports one arbitrary file of
            # the namespace (the resolver refuses it), so the per-type edges
            # it implies are emitted here: an identifier named in this file
            # links to the single file declaring it in an explicitly-used
            # namespace, under the same unique-declarer rule as the other
            # tiers.
            tiers.append(
                ScopeTier(
                    hint=_EXPLICIT_USING_HINT,
                    lookup=lambda ident: _declarers(explicit_ns, ident),
                )
            )
        if global_ns:
            tiers.append(
                ScopeTier(
                    hint=_GLOBAL_USING_HINT,
                    lookup=lambda ident: (
                        set() if ident in explicit_types else _declarers(global_ns, ident)
                    ),
                )
            )
        return FileScope(tiers=tuple(tiers), shadowed=aliases)

    paths = sorted(set(cs_texts) if scan_paths is None else set(cs_texts) & scan_paths)
    usings = {path: usings_of(path, cs_texts[path]) for path in paths}
    bound: dict[str, dict[str, tuple[list[str], str]]] = {}
    scan_texts: dict[str, str] = {}
    for path in paths:
        bound[path], scan_texts[path] = _qualified_refs(
            path, cs_texts[path], qualified, usings[path].project
        )
    count = emit_scope_edges(
        graph,
        ((path, scan_texts[path]) for path in paths),
        plan,
        skip_names=_BCL_COMMON_TYPES,
    )
    # After the bare-name scan, so a file naming one target both ways keeps
    # every name on one edge, under the hint the scan gave it.
    for path, found in bound.items():
        _merge_names(graph, path, found)
        count += add_hint_edges(graph, path, found)
    # Last, so a comment only links a file no code of this one names.
    return count + emit_scope_edges(
        graph,
        ((path, "\n".join(m.group() for m in _comments(cs_texts[path]))) for path in paths),
        lambda path, text: in_comments(plan(path, text)),
        skip_names=_BCL_COMMON_TYPES,
    )
