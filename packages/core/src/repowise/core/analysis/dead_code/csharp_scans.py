"""Which types a C# repository's own source scans assemblies for.

``typeFinder.FindClassesOfType<IConsumer>()`` instantiates every class
assignable to ``IConsumer`` and names none of them. This module reads the
scanned types off the calls; :mod:`.csharp_reachability` decides which classes
reach them.

Five kinds of scan are read, from code with comments and strings blanked:

- a type finder: a library's (:data:`_LIBRARY_FINDERS`) or the repository's
  own, recognised by what its body does (:func:`_type_finders`);
- a reflection loop that tests a set of types against one it spells out
  (:func:`_looped_types`);
- a registration of an assembly's types by name suffix
  (:func:`_registered_suffixes`), which scans for a name, not a type;
- a library's assembly registration
  (:func:`~repowise.core.ingestion.framework_edges.dotnet_discovery.registered_bases`);
- a wildcard ``@addTagHelper`` in a Razor view.

Ceilings, each of which only hides a finding: a finder is matched by method
name, so an unrelated method of the same name counts, and a registration
counts for every project, because a host loads plugin assemblies that its own
project does not reference.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from collections.abc import Set as AbstractSet
from functools import cached_property
from typing import Any, NamedTuple

from ...code_origin import path_origin
from ...ingestion.framework_edges.dotnet_discovery import code_text, registered_bases
from ...ingestion.type_names import bare_type_name
from .constants import VIEW_COMMENT, VIEW_SUFFIXES
from .file_reachability import CSHARP_SUFFIX

#: The contract every Razor tag helper implements.
TAG_HELPER_CONTRACT = "ITagHelper"

#: Library calls that instantiate or register every type assignable to the one
#: they are given: the jellyfin/Emby plugin host (``GetExports<T>``,
#: ``GetExportTypes<T>``), MEF (``GetExportedValues<T>``), Scrutor
#: (``AssignableTo<T>()``) and Autofac (``AsClosedTypesOf(typeof(T<>))``).
_LIBRARY_FINDERS: frozenset[str] = frozenset(
    {"GetExports", "GetExportTypes", "GetExportedValues", "AssignableTo", "AsClosedTypesOf"}
)
#: The test of a reflection loop: ``typeof(T).IsAssignableFrom(t)``,
#: ``t.IsAssignableTo(typeof(T))``, ``t.IsSubclassOf(typeof(T))``. Groups: the
#: type and the subject of the first spelling, then of the second.
_REFLECTION_TEST = re.compile(
    r"\btypeof\s*\(\s*([A-Za-z_][\w.]*)\s*(?:<[^()]*)?\)\s*\.\s*IsAssignableFrom\s*\(\s*(\w*)\s*(?=\)?)"
    r"|\b(\w+)\s*\.\s*(?:IsAssignableTo|IsSubclassOf)\s*\(\s*typeof\s*\(\s*([A-Za-z_][\w.]*)"
)
#: The same test on a type the method did not spell out: a variable
#: (``assignTypeFrom.IsAssignableFrom(t)``, ``t.IsSubclassOf(baseType)``) or a
#: type parameter (``typeof(T)``, groups 1 and 2).
_PARAMETRIC_TEST = re.compile(
    r"(?:\btypeof\s*\(\s*([A-Za-z_]\w*)\s*\)|\b(?!typeof\b)[A-Za-z_]\w*)\s*\.\s*IsAssignableFrom\b"
    r"|\b(?:IsAssignableTo|IsSubclassOf)\s*\(\s*(?:typeof\s*\(\s*([A-Za-z_]\w*)\s*\)|(?!typeof\b)\w)"
)
#: Reading a set of types: ``assembly.GetTypes()``, ``GetExportedTypes()``, a
#: helper such as ``GetLoadableTypes()``, the ``DefinedTypes`` property, or a
#: collection (``Type[]``, ``IEnumerable<Type>``).
_TYPE_ENUMERATION = re.compile(
    r"\b(?:Get\w*Types|DefinedTypes|ExportedTypes)\b|\bType\s*\[\s*\]|<\s*Type\s*>"
)
#: A variable that runs over a set: ``t => ...`` or ``foreach (var t in ...)``.
_LOOP_VARIABLE = re.compile(r"\b(\w+)\s*=>|\bforeach\s*\(\s*[\w.]+\s+(\w+)\s+in\b")
_TEST_HINTS: tuple[bytes, ...] = (b"IsAssignable", b"IsSubclassOf")
_ATTRIBUTE_HINTS: tuple[bytes, ...] = (b"GetCustomAttribute", b"IsDefined", b"AttributeType")
#: Two more tests of a reflection loop. A comparison of an implemented
#: interface or a base with a type it spells out
#: (``i.GetGenericTypeDefinition() == typeof(IHandler<>)``, ``t.BaseType ==
#: typeof(Entity)``, or ``i => i == typeof(IHandler)`` over ``GetInterfaces()``):
#: plain type equality selects the one type, not its subclasses, so it is no
#: scan. And a call on the loop variable that is handed one
#: (``type.HasInterface(typeof(IHandler<>))``).
_TYPE_COMPARISON = re.compile(
    r"(?:GetGenericTypeDefinition\s*\(\s*\)|\bBaseType|(?P<param>\b\w+\s*=>\s*\w+))"
    r"\s*==\s*typeof\s*\(\s*(?P<type>[A-Za-z_][\w.]*)"
)
_HANDED_TYPE = re.compile(r"\b(\w+)\s*\.\s*(?!Equals\b)\w+\s*\(\s*typeof\s*\(\s*([A-Za-z_][\w.]*)")
#: ``typeof(IFoo<>)`` as an argument. ``typeof(Host).Assembly`` says where to
#: look, not what for.
_TYPEOF_ARGUMENT = re.compile(r"\btypeof\s*\(\s*([A-Za-z_][\w.]*)\s*(?:<[^()]*)?\)(?!\s*\.)")
#: ``typeof(IFoo<>)`` as an element of a collection: the types a loop hands a
#: finder by variable (``foreach (var t in openTypes) ...AsClosedTypesOf(t)``).
_TYPEOF_ELEMENT = re.compile(
    r"(?<=[\[{,])\s*typeof\s*\(\s*([A-Za-z_][\w.]*)\s*(?:<[^()]*)?\)(?=\s*[,}\]])"
)
#: Reading an attribute a type or member carries: ``t.GetCustomAttribute<FooAttribute>()``,
#: ``t.IsDefined(typeof(FooAttribute), false)``, ``Attribute.GetCustomAttribute(t, typeof(Foo))``
#: and ``a.AttributeType == typeof(Foo)``.
_ATTRIBUTE_READ = re.compile(
    r"\b(?:GetCustomAttributes?|IsDefined)\s*"
    r"(?:<\s*(?:\w+::)?([A-Za-z_][\w.]*)"
    r"|\((?:[^();]|\([^();]*\))*?\btypeof\s*\(\s*(?:\w+::)?([A-Za-z_][\w.]*))"
    r"|\bAttributeType\s*==\s*typeof\s*\(\s*(?:\w+::)?([A-Za-z_][\w.]*)"
)
_VARIABLE = re.compile(r"\s*[A-Za-z_]\w*\s*")
#: A ``Name.EndsWith(...)`` call, read in code with strings blanked, so a filter
#: in a comment registers nothing.
_SUFFIX_CALL = re.compile(r"\bName\s*\.\s*EndsWith\s*\(")
#: ``builder.RegisterAssemblyTypes(asm).Where(t => t.Name.EndsWith("Repository"))``
#: (Autofac), ``AddClasses(c => c.Where(...))`` (Scrutor) or a loop over
#: ``GetTypes()``.
_SUFFIX_FILTER = re.compile(r"""\bName\s*\.\s*EndsWith\s*\(\s*"(\w+)\"""")
_TYPE_REGISTRATION = re.compile(r"\b(?:RegisterAssemblyTypes|AddClasses)\b")
#: A registration of an assembly's classes under the interfaces they implement:
#: Autofac ``RegisterAssemblyTypes(asm).AsImplementedInterfaces()``, Scrutor
#: ``AddClasses().AsImplementedInterfaces()`` and DryIoc
#: ``RegisterMany(assemblies, ...)``. ``RegisterType<Foo>().AsImplementedInterfaces()``
#: and ``RegisterMany<Foo>()`` register one class, so they are not this.
_AS_INTERFACES = re.compile(r"\bAsImplementedInterfaces\s*\(")
_ASSEMBLY_TYPES = re.compile(r"\b(?:RegisterAssemblyTypes|AddClasses|FromAssembl\w*)\s*\(")
_REGISTER_MANY_ASSEMBLIES = re.compile(r"\bRegisterMany\s*\([^;]{0,400}?[Aa]ssembl")
_INTERFACE_HINT = re.compile(rb"AsImplementedInterfaces|RegisterMany")
#: An instance created from a type held in a variable and cast to the contract
#: it must meet: ``(IPlugin)Activator.CreateInstance(type)`` or ``... as
#: IPlugin``. The type is computed (``assembly.GetType(name)``), so every class
#: meeting the contract can be the one created. ``typeof(Foo)`` names its class,
#: also when it is built first (``var t = typeof(Foo<>).MakeGenericType(a)``).
#: Groups: the cast and its arguments, then the arguments and the ``as`` type.
_CREATED_AS = re.compile(
    r"\(\s*([A-Za-z_][\w.]*)\s*(?:<[^()]*>)?\s*\)\s*(?:Activator|ActivatorUtilities)\s*\.\s*"
    r"CreateInstance\s*\((?!\s*typeof\b)([^;()]{0,200})"
    r"|\b(?:Activator|ActivatorUtilities)\s*\.\s*CreateInstance\s*\((?!\s*typeof\b)([^;]{0,400}?)\)\s+as\s+"
    r"([A-Za-z_][\w.]*)"
)
#: ``CreateInstance(item.GetType(), ...)``: another instance of a type already
#: created, which scans for nothing.
#: The cast spelling's arguments stop at the first parenthesis (``x.GetType``).
_COPIED_TYPE = re.compile(r"[^,]*\.\s*GetType\b\s*(?:\(\s*\)\s*)?(?:,|$)")
#: ``t = typeof(Foo<>)...``: a variable holding a type the code spells out.
_TYPEOF_ASSIGNED = re.compile(r"\b(\w+)\s*=\s*typeof\s*\(")
_WORD = re.compile(r"\b\w+\b")
#: The type's own name at the head of a type argument: ``Ns.IFoo`` of ``Ns.IFoo<A>``.
_TYPE_NAME = re.compile(r"\s*([A-Za-z_][\w.]*)")
#: ``@addTagHelper *, Assembly`` loads every tag helper of that assembly. The
#: ASP.NET Core assemblies hold only their own, and a directive naming one
#: class is an ordinary use of its name.
_TAG_HELPER_SCAN = re.compile(
    rb"^[ \t]*@addTagHelper[ \t]+(?:[^\s,*][^\n,*]*)?\*[^\n,]*,[ \t]*(?!Microsoft\.AspNetCore\.)\w",
    re.MULTILINE,
)
#: Origins whose code never runs in the product: a test that scans an assembly
#: checks the host, and a documentation sample shows how to.
_UNRUN_ORIGINS: frozenset[str] = frozenset({"test", "docs_example"})
#: Symbol kinds that hold other declarations rather than statements.
_CONTAINER_KINDS: frozenset[str] = frozenset(
    {"class", "interface", "struct", "enum", "record", "module", "namespace"}
)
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


class _Source:
    """One C# file, its code read once and only when a pass asks."""

    def __init__(self, graph: Any, path: str, blob: bytes) -> None:
        self.blob = blob
        self._symbols = [
            graph.nodes.get(symbol, {})
            for _, symbol, edge in graph.out_edges(path, data=True)
            if edge.get("edge_type") == "defines"
        ]

    @cached_property
    def text(self) -> str:
        return self.blob.decode("utf-8", "ignore")

    @cached_property
    def code(self) -> str:
        return code_text(self.text)

    @cached_property
    def _lines(self) -> list[str]:
        return self.code.split("\n")

    @cached_property
    def _text_lines(self) -> list[str]:
        return self.text.split("\n")

    def _spans(self, kinds: AbstractSet[str] | None = None) -> Iterator[tuple[str, int, int]]:
        """``(name, first line index, end)`` of each member, or of the given *kinds*."""
        for data in self._symbols:
            kind = data.get("kind")
            if kind in kinds if kinds else kind not in _CONTAINER_KINDS:
                start = max((data.get("start_line") or 1) - 1, 0)
                yield data.get("name") or "", start, data.get("end_line") or 0

    def methods(self) -> Iterator[tuple[str, str]]:
        """``(name, code)`` of every method."""
        for name, start, end in self._spans(frozenset({"method"})):
            if name:
                yield name, "\n".join(self._lines[start:end])

    def regions(self) -> Iterator[tuple[str, str]]:
        """``(code, source)`` of each member, then of the statements outside them.

        The source keeps the strings the code blanks.
        """
        rest = list(self._lines)
        for _name, start, end in self._spans():
            yield "\n".join(self._lines[start:end]), "\n".join(self._text_lines[start:end])
            rest[start:end] = [""] * len(rest[start:end])
        for statement in "\n".join(rest).split(";"):
            yield statement, statement


class Scans(NamedTuple):
    """What a repository's source scans assemblies for."""

    #: Simple names of types whose implementations are collected.
    types: frozenset[str]
    #: Class-name endings an assembly's types are registered by.
    suffixes: tuple[str, ...]
    #: Whether a container registers every class of an assembly under each
    #: interface it implements, so a class implementing one that code uses is
    #: reachable.
    by_interface: bool = False
    #: Simple names of attributes read off the types of an assembly.
    attributes: frozenset[str] = frozenset()


def read_scans(graph: Any, source_map: Mapping[str, bytes]) -> Scans:
    """The types and class-name endings the product's source scans for."""
    run = [(p, b) for p, b in source_map.items() if _is_run(graph, p)]
    sources = [_Source(graph, path, blob) for path, blob in run if path.endswith(CSHARP_SUFFIX)]
    finders = _type_finders(sources)
    types = {name for source in sources for name in _source_types(source, finders)}
    if any(_loads_tag_helpers(blob) for path, blob in run if path.endswith(VIEW_SUFFIXES)):
        types.add(TAG_HELPER_CONTRACT)
    suffixes = {suffix for source in sources for suffix in _registered_suffixes(source)}
    by_interface = any(
        _registers_by_interface(source) for source in sources if _INTERFACE_HINT.search(source.blob)
    )
    attributes = {name for source in sources for name in _read_attributes(source)}
    return Scans(
        frozenset(types), tuple(sorted(suffixes)), by_interface, frozenset(attributes)
    )


def _source_types(source: _Source, finders: _Finders) -> Iterator[str]:
    """Simple names of the types the scans in *source* collect."""
    yield from registered_bases(source.text)
    for raw in (*_found_types(source, finders), *_looped_types(source), *_created_types(source)):
        name = bare_type_name(raw)
        if not raw.startswith("System.") and name not in _UNSCANNED_TYPES:
            yield name


def _read_attributes(source: _Source) -> Iterator[str]:
    """The attributes a member enumerating types reads.

    Which of the types, or of their members, it reads them off is not tracked:
    a wider match only widens a rescue.
    """
    if not any(hint in source.blob for hint in _ATTRIBUTE_HINTS):
        return
    for code, _text in source.regions():
        reads = _ATTRIBUTE_READ.finditer(code) if _TYPE_ENUMERATION.search(code) else ()
        names = {bare_type_name(match[match.lastindex or 0]) for match in reads}
        yield from names - _UNSCANNED_TYPES


def _is_run(graph: Any, path: str) -> bool:
    """Whether *path* is a C# file or Razor view the product runs."""
    return (
        path.endswith((CSHARP_SUFFIX, *VIEW_SUFFIXES))
        and not graph.nodes.get(path, {}).get("is_test", False)
        and path_origin(path) not in _UNRUN_ORIGINS
    )


def _loads_tag_helpers(view: bytes) -> bool:
    return b"@addTagHelper" in view and bool(_TAG_HELPER_SCAN.search(VIEW_COMMENT.sub(b"", view)))


class _Finders:
    """Calls to any of *names*, each by method name.

    By name alone, every overload and the interface a finder is called through
    count.
    """

    def __init__(self, names: AbstractSet[str]) -> None:
        alternatives = "|".join(re.escape(name) for name in sorted(names))
        # ``Is.AssignableTo<T>()`` and ``Is.Not.AssignableTo<T>()`` are NUnit
        # assertions, not scans.
        self._call = re.compile(rf"(?<!\bIs\.)(?<!\bNot\.)\b(?:{alternatives})\s*(?=[<(])")
        self._quick = re.compile(alternatives.encode())

    def in_source(self, source: _Source) -> bool:
        return self._quick.search(source.blob) is not None

    def types(self, code: str) -> Iterator[str]:
        """The types *code* hands a finder, as type arguments or ``typeof`` arguments.

        All of them: which one the finder scans for is not tracked, and a
        wider match only widens a rescue.
        """
        for match in self._call.finditer(code):
            arguments, end = _bracketed(code, match.end())
            if code[match.end()] == "(":
                yield from _TYPEOF_ARGUMENT.findall(arguments)
                if _VARIABLE.fullmatch(arguments):
                    yield from _TYPEOF_ELEMENT.findall(code)
            elif code[end : end + 1] == "(":
                yield from _top_level_types(arguments)


def _bracketed(code: str, start: int) -> tuple[str, int]:
    """The text inside the bracket opening at *start*, and the index after it.

    Empty when it does not close within its statement.
    """
    opener = code[start]
    closer = {"<": ">", "(": ")"}[opener]
    depth = 0
    for index in range(start, len(code)):
        char = code[index]
        if char in ";{":
            break
        depth += (char == opener) - (char == closer)
        if not depth:
            return code[start + 1 : index], index + 1
    return "", start


def _top_level_types(arguments: str) -> Iterator[str]:
    """``A`` and ``Ns.B`` for ``A<C, D>, Ns.B``."""
    depth = 0
    part = ""
    for char in arguments + ",":
        if char == "," and not depth:
            if name := _TYPE_NAME.match(part):
                yield name.group(1)
            part = ""
            continue
        depth += (char == "<") - (char == ">")
        part += char


def _found_types(source: _Source, finders: _Finders) -> Iterator[str]:
    if finders.in_source(source):
        for code, _text in source.regions():
            yield from finders.types(code)


_COMMENT = re.compile(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*(?:.*?\*/|.*)', re.DOTALL)


def _code_without_comments(text: str) -> str:
    """*text* with comments blanked and string literals kept."""
    return _COMMENT.sub(lambda m: m.group() if m.group().startswith('"') else " ", text)


def _registers_by_interface(source: _Source) -> bool:
    """Whether *source* registers an assembly's classes under their interfaces."""
    for statement in source.code.split(";"):
        if _REGISTER_MANY_ASSEMBLIES.search(statement):
            return True
        if _AS_INTERFACES.search(statement) and _ASSEMBLY_TYPES.search(statement):
            return True
    return False


def _created_types(source: _Source) -> Iterator[str]:
    """The contracts an instance created from a computed type is cast to."""
    if b"CreateInstance" not in source.blob:
        return
    for code, _text in source.regions():
        if "CreateInstance" not in code:
            continue
        spelled = set(_TYPEOF_ASSIGNED.findall(code))
        for cast, cast_args, as_args, as_type in _CREATED_AS.findall(code):
            arguments = cast_args or as_args
            if spelled.isdisjoint(_WORD.findall(arguments)) and not _COPIED_TYPE.match(arguments):
                yield cast or as_type


def _registered_suffixes(source: _Source) -> Iterator[str]:
    """``Repository`` where an assembly's types are registered by that name ending."""
    if b"EndsWith" not in source.blob:
        return
    for code, text in source.regions():
        registers = _TYPE_REGISTRATION.search(code) or _TYPE_ENUMERATION.search(code)
        if registers and _SUFFIX_CALL.search(code):
            yield from _SUFFIX_FILTER.findall(_code_without_comments(text))


def _type_finders(sources: list[_Source]) -> _Finders:
    """The library's type finders and the repository's own.

    One of its own is a method whose body enumerates types and tests each
    against a type it was handed, or that hands its own type parameter to a
    finder (``CacheServices<T>()`` calling ``GetInstances<T>()``), at any depth.
    """
    names = {
        name
        for source in sources
        if any(hint in source.blob for hint in _TEST_HINTS)
        for name, body in source.methods()
        if _is_type_finder(name, body)
    } | _LIBRARY_FINDERS
    fresh: AbstractSet[str] = names
    while fresh:
        calls = _Finders(fresh)
        fresh = {
            name
            for source in sources
            if calls.in_source(source)
            for name, body in source.methods()
            if _type_parameters(name, body).intersection(calls.types(body))
        } - names
        names |= fresh
    return _Finders(names)


def _is_type_finder(name: str, body: str) -> bool:
    """Whether the method *name* enumerates types and tests them against one it was handed.

    A test against a variable counts only when the method is handed a type, as a
    type parameter or a ``Type`` parameter: a finder is matched by name alone.
    """
    if not _TYPE_ENUMERATION.search(body):
        return False
    type_params = _type_parameters(name, body)
    handed = bool(type_params) or _takes_type(name, body)
    return any(
        spelled in type_params if (spelled := match.group(1) or match.group(2)) else handed
        for match in _PARAMETRIC_TEST.finditer(body)
    )


def _takes_type(name: str, body: str) -> bool:
    """Whether *name* is declared with a ``Type`` parameter: ``Find(Type baseType)``."""
    return re.search(rf"\b{re.escape(name)}\s*\([^()]*\bType\s+\w+", body) is not None


def _type_parameters(name: str, body: str) -> frozenset[str]:
    """``{"T"}`` for a method declared ``IEnumerable<Type> Find<T>(bool only)``."""
    match = re.search(rf"\b{re.escape(name)}\s*<([^<>()]*)>\s*\(", body)
    return frozenset(part.strip() for part in match.group(1).split(",")) if match else frozenset()


def _looped_types(source: _Source) -> Iterator[str]:
    """The types a reflection loop in *source* spells out.

    Only where a set of types is at hand: the member enumerates types, or the
    tested variable runs over a set. Elsewhere the test asks about one type
    (``typeof(BaseModel).IsAssignableFrom(map.Type)`` in a mapping rule) and
    loads nothing.
    """
    if b"typeof" not in source.blob:
        return
    for code, _text in source.regions():
        enumerates = _TYPE_ENUMERATION.search(code) is not None
        loop_variables = {a or b for a, b in _LOOP_VARIABLE.findall(code)}
        for from_type, from_subject, to_subject, to_type in _REFLECTION_TEST.findall(code):
            if enumerates or (from_subject or to_subject) in loop_variables:
                yield from_type or to_type
        if enumerates:
            yield from _compared_types(code, loop_variables)


def _compared_types(code: str, loop_variables: AbstractSet[str]) -> Iterator[str]:
    """The interfaces and bases a member enumerating types compares or hands over."""
    interfaces = "GetInterfaces" in code
    for match in _TYPE_COMPARISON.finditer(code):
        if interfaces or not match.group("param"):
            yield match.group("type")
    for subject, handed in _HANDED_TYPE.findall(code):
        if subject in loop_variables:
            yield handed
