"""Calls into packages, mixed into ``CallResolver``.

A call the resolver bound to no repo symbol is kept as an
:class:`~.external_calls.ExternalCallSite` when an import of the caller's file
provably binds its callee to an ``external:`` node. Proof is the import
binding itself, read as the resolver reads it: a function-local import binds
its name only inside that function, a name a parameter or local rebinds is not
the import's, and a binding the import maps only guess at is refused. Nothing is
inferred through barrels, star imports or dynamic loads.

A module a test runner swaps for a mock is not the package either: in a file
that calls ``jest.mock("m")`` (or ``vi.mock``, ``doMock``,
``unstable_mockModule``), and in a test file when the repo holds a manual mock
``__mocks__/m.js``, a call on ``m`` runs the mock.

A type a file names is held by the innermost symbol the source declares around
its line, and a name in a Java type's header by that type. Ceilings: a construction
is held by the generated member that starts on its line; a name on a line where a
written member starts may be held by that member (in C#, also a type's header); of
two types of one name declared on one line, a header name may be held and bound as the other's;
a name in a record's compact constructor written on the record's header line is held
by the record.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from ..code_origin import path_origin
from ..symbol_spans import symbol_at
from .call_inheritance import _EXTERNAL_PREFIX
from .call_receiver_typing._shared import _FUNCTION_KINDS, _TYPE_KINDS
from .call_receiver_typing.csharp import CSharpTypeVisibility
from .call_receiver_typing.java import JavaTypeVisibility
from .external_calls import (
    EXTERNAL_CALL_ECOSYSTEMS,
    BoundType,
    ExternalCallSite,
    ExternalRefKind,
    package_root,
)
from .languages.receiver_types import external_type_name
from .models import CallSite, NamedBinding, Symbol, TypeMention
from .parser_helpers import _find_enclosing_symbol
from .resolvers.java import java_package_of
from .source_text import source_bytes
from .symbol_identity import module_symbol_id
from .type_names import strip_type_arguments

#: Specifier prefixes that are path aliases, never an npm package name.
_ALIAS_PREFIXES = ("~", "#", "$", "/")
#: ``<runner>.<method>(spec, ...)`` calls that replace *spec* for the whole file
#: (Jest and Vitest hoist them above the imports).
_MOCK_RUNNERS = frozenset({"jest", "vi"})
_MOCK_METHODS = frozenset({"mock", "doMock", "unstable_mockModule"})
#: The method name at a call's ``start_byte``, then a plain string first argument.
_MOCK_SPEC = re.compile(rb"[\w$]+\s*\(\s*(['\"`])([^'\"`\\\r\n]+)\1")
#: A partial mock keeps the real module, so it replaces nothing provably: a
#: factory with a parameter (Vitest's ``importOriginal``), or one that reads
#: the original through ``requireActual("m")`` / ``importActual("m")``.
_FACTORY_TAKES_ORIGINAL = re.compile(
    rb"\s*,\s*(?:async\s*)?(?:\(\s*[\w${\[]|[\w$]+\s*=>|function\s*[\w$]*\s*\(\s*[\w${\[])"
)
_ACTUAL_OF = rb"(?:requireActual|importActual)\s*(?:<[^>()]*>)?\s*\(\s*['\"`]%s['\"`]"
#: No factory (an automock), or an inline one whose text can be read. A factory
#: passed by name is defined elsewhere, so what it keeps is unknown.
_READABLE_FACTORY = re.compile(rb"\s*(?:\)|,\s*(?:async\s*)?(?:\(|function\b))")
_MOCKS_DIR = "__mocks__"
_JS_SUFFIXES = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts")


def repo_roots(paths: Iterable[str]) -> frozenset[str]:
    """Top-level directory and module names of *paths* and of their ``src/``.

    A package call whose module starts with one of these is refused as the
    repo's own code, so a patch that changes this set re-resolves the files
    calling into the names that moved.
    """
    names: set[str] = set()
    for path in paths:
        parts = path.split("/")
        for start in (0, 1) if parts[0] == "src" else (0,):
            if len(parts) > start:
                names.add(parts[start].split(".", 1)[0])
    names.discard("src")
    return frozenset(names)


def manual_mocks(paths: Iterable[str]) -> frozenset[str]:
    """Modules a ``__mocks__/`` file among *paths* stands in for (``@scope/pkg``).

    Ceiling: Jest applies a package's manual mock only from a ``roots``
    directory; any ``__mocks__/`` here counts, which can refuse a real call
    only in a test file.
    """
    names: set[str] = set()
    for path in paths:
        parts = path.split("/")
        if _MOCKS_DIR not in parts[:-1] or not path.endswith(_JS_SUFFIXES):
            continue
        at = len(parts) - 1 - parts[::-1].index(_MOCKS_DIR)
        rest = parts[at + 1 :]
        rest[-1] = rest[-1].rsplit(".", 1)[0]
        if len(rest) > 1 and rest[-1] == "index":
            rest.pop()
        names.add("/".join(rest))
    return frozenset(names)


def module_root(ecosystem: str, module: str) -> str:
    """The first segment of *module*'s package, as :func:`repo_roots` names it."""
    return package_root(ecosystem, module).split("/", 1)[0]


@dataclass(frozen=True)
class TypeBinder:
    """How one language binds a type name to a fully qualified non-repo type.

    Each callable takes the resolver first. *bind* is ``(file, scope symbol,
    name as written) -> BoundType``, None for a repo type or one it cannot
    prove; *static_member* is ``(file, name) -> (type, member)`` for a name a
    static import binds; *import_rows* is ``file -> (line, local name, target,
    member)`` per import of non-repo code.

    A language that proves the member too reads its own calls and mentions:
    *call* is ``(file, call) -> (type, local name, member, kind)`` and
    *mention* ``(file, scope symbol, mention) -> (type, local name, member)``.
    """

    bind: Callable[[Any, str, str, str], BoundType | None]
    static_member: Callable[[Any, str, str], tuple[BoundType, str] | None] | None
    import_rows: Callable[[Any, str], Iterable[tuple[int, str, BoundType, str]]]
    call: (
        Callable[[Any, str, CallSite], tuple[BoundType, str, str, ExternalRefKind] | None] | None
    ) = None
    mention: (
        Callable[[Any, str, str, TypeMention], tuple[BoundType, str, str] | None] | None
    ) = None

    def read_mention(
        self, resolver: Any, file_path: str, scope_id: str, mention: TypeMention
    ) -> tuple[BoundType, str, str] | None:
        """``(type, local name, member)`` of *mention*, None for a repo or unproven type."""
        if self.mention is not None:
            return self.mention(resolver, file_path, scope_id, mention)
        target = self.bind(resolver, file_path, scope_id, mention.name)
        member = "<init>" if mention.kind == "new" else ""
        return None if target is None else (target, mention.name, member)


#: Languages whose references bind through type names, not import bindings:
#: every reference to a non-repo type is recorded, with its kind. Any other
#: language of :data:`EXTERNAL_CALL_ECOSYSTEMS` records calls through an import
#: binding (:meth:`ExternalCallsMixin._call_binding`).
TYPE_BINDERS: dict[str, TypeBinder] = {
    "csharp": TypeBinder(
        CSharpTypeVisibility._csharp_external_type,
        None,
        CSharpTypeVisibility._csharp_import_rows,
        CSharpTypeVisibility._csharp_call,
        CSharpTypeVisibility._csharp_mention,
    ),
    "java": TypeBinder(
        JavaTypeVisibility._java_external_type,
        JavaTypeVisibility._java_static_member,
        JavaTypeVisibility._java_import_rows,
    ),
}

#: Receivers that name the caller's own object, never a type.
_SELF_RECEIVERS = frozenset({"this", "super"})


class ExternalCallsMixin:
    def _external_call_site(self, file_path: str, call: CallSite) -> ExternalCallSite | None:
        """The package call *call* makes, when its binding is proven; else None."""
        language = self._language_of(file_path) or ""  # type: ignore[attr-defined]
        ecosystem = EXTERNAL_CALL_ECOSYSTEMS.get(language)
        caller_id = call.caller_symbol_id
        if ecosystem is None or caller_id is None or call.edge_type != "calls":
            return None
        # A chained call's receiver is a value, which only an engine types.
        chained = call.receiver_call is not None or call.on_unnamed_object
        binder = TYPE_BINDERS.get(language)
        if binder is not None:
            return (
                None
                if chained
                else self._typed_call_site(binder, file_path, call, language, ecosystem)
            )
        engine = self._engine_for(file_path)  # type: ignore[attr-defined]
        found = None if chained else self._call_binding(file_path, call, language)
        if found is not None:
            binding, attributes = found
            if self._runs_package(engine, file_path, call, binding, ecosystem):
                return _site(file_path, call.line, caller_id, ecosystem, binding, attributes)
        return self._engine_typed_site(engine, file_path, call, ecosystem)

    def _engine_typed_site(
        self, engine: Any, file_path: str, call: CallSite, ecosystem: str
    ) -> ExternalCallSite | None:
        """The call *call* makes on a value whose library type the engine knows."""
        on = engine.receiver(file_path, call)
        if on is None:
            return None
        module = self._module_of_type(file_path, on.type)
        if self._names_repo_code(ecosystem, module):
            return None
        if ecosystem == "npm" and self._mocked_away(file_path, module):
            return None
        inner = call.receiver_call
        return ExternalCallSite(
            file_path=file_path,
            line=call.line,
            caller_symbol_id=call.caller_symbol_id or "",
            ecosystem=ecosystem,
            module=on.type,
            package=package_root(ecosystem, module),
            external_node=f"{_EXTERNAL_PREFIX}{module}",
            local_name=call.receiver_name or (f"{inner.target_name}()" if inner is not None else ""),
            symbol_path=call.target_name,
            binding=on.known_by,
        )

    def _module_of_type(self, file_path: str, name: str) -> str:
        """The import specifier in a type's full name (``pg`` in ``pg.Pool``): one this file
        imports, else what stands before the first part written like a type."""
        imported = [
            source
            for binding in self._import_bindings.get(file_path, {}).values()  # type: ignore[attr-defined]
            if (source := (binding.source_file or "")).startswith(_EXTERNAL_PREFIX)
        ]
        sources = (source[len(_EXTERNAL_PREFIX) :] for source in imported)
        held = max((s for s in sources if name.startswith(f"{s}.")), key=len, default=None)
        if held is not None:
            return held
        folder, slash, last = name.rpartition("/")
        head, *rest = last.split(".")
        for part in rest[:-1]:
            if part == "default" or part.lstrip("_")[:1].isupper():
                break
            head = f"{head}.{part}"
        return f"{folder}{slash}{head}"

    def _typed_call_site(
        self, binder: TypeBinder, file_path: str, call: CallSite, language: str, ecosystem: str
    ) -> ExternalCallSite | None:
        """The call *call* makes on a non-repo type, for a language of :data:`TYPE_BINDERS`."""
        # No argument list: the site names a method without calling it (``Api::send``).
        if call.argument_count is None:
            return None
        if binder.call is not None:
            read = binder.call(self, file_path, call)
        else:
            read = self._named_type_call(binder, file_path, call, language)
        if read is None:
            return None
        return _type_site(file_path, call.line, call.caller_symbol_id or "", ecosystem, *read)

    def _named_type_call(
        self, binder: TypeBinder, file_path: str, call: CallSite, language: str
    ) -> tuple[BoundType, str, str, ExternalRefKind] | None:
        """``(type, name as written, member, kind)`` of a call, for a binder with no *call*.

        A bare name a static import binds is a ``static_call``. A receiver
        that is a variable is typed by its declaration in this file, and the
        type bound (``call``); one that is no variable is a type name
        (``static_call``, or ``call`` when written ``new X().m()`` or
        ``((X) x).m()``). Ceiling: a field declared in a repo ancestor's file,
        a field path (``a.b.m()``) and a ``var`` no construction types are not read.
        """
        receiver = call.receiver_name
        if not receiver:
            static_member = binder.static_member
            member = static_member and static_member(self, file_path, call.target_name)
            return (member[0], call.target_name, member[1], "static_call") if member else None
        found = self._receiver_written_type(file_path, call, language, receiver)
        if found is None:
            return None
        written, kind = found
        target = binder.bind(self, file_path, call.caller_symbol_id or "", written)
        # An all-capitals name no import names is a constant far more often than a type.
        if target is None or (target.binding == "wildcard" and written.isupper()):
            return None
        return target, receiver, call.target_name, kind

    def _receiver_written_type(
        self, file_path: str, call: CallSite, language: str, receiver: str
    ) -> tuple[str, ExternalRefKind] | None:
        """The type *receiver* is written as, and the call's kind: a variable's
        declared type (``call``), else the receiver as a type name."""
        caller_id = call.caller_symbol_id or ""
        head = receiver.partition(".")[0]
        if head in _SELF_RECEIVERS or not head.isidentifier():
            return None
        declared, scope, declared_in = self._receiver_type_and_scope(  # type: ignore[attr-defined]
            file_path, caller_id, language, head, call.line
        )
        # A variable whose type the scan cannot read (``org.other.Conn c``, ``T c``)
        # leaves the field of its name to answer, so the method is asked too.
        caller = self._symbols_by_id.get(caller_id)
        if (
            language == "java"
            and scope == "field"
            and getattr(caller, "kind", None) in _FUNCTION_KINDS
            and self._declares_name(file_path, caller_id, head)  # type: ignore[attr-defined]
        ):
            return None
        if declared is not None or self._body_binds(file_path, caller_id, language, head):  # type: ignore[attr-defined]
            # ``a.b.m()``, or a field typed in another file: not read.
            if "." in receiver or declared_in != file_path:
                return None
            written = _written_type(declared)
            return (written, "call") if written is not None else None
        if not _type_path(receiver):
            return None  # ``System.out``, ``Foo.CONSTANT``: a field, typed by nothing here
        return receiver, _type_receiver_kind(self._raw_source(file_path), call.start_byte)  # type: ignore[attr-defined]

    def external_refs_of_file(self, file_path: str) -> list[ExternalCallSite]:
        """The non-call references of *file_path* to non-repo types: its imports
        and the types it names (:attr:`ParsedFile.type_mentions`), for a
        language of :data:`TYPE_BINDERS`. A check that raises is counted in
        ``external_call_failures`` and the file's rows are left out."""
        language = self._language_of(file_path) or ""  # type: ignore[attr-defined]
        binder = TYPE_BINDERS.get(language)
        if binder is None:
            return []
        try:
            return self._type_refs_of_file(binder, file_path, EXTERNAL_CALL_ECOSYSTEMS[language])
        except Exception:  # a derived record never fails the graph
            self.external_call_failures += 1  # type: ignore[attr-defined]
            return []

    def _type_refs_of_file(
        self, binder: TypeBinder, file_path: str, ecosystem: str
    ) -> list[ExternalCallSite]:
        module_id = module_symbol_id(file_path)
        out = [
            _type_site(file_path, line, module_id, ecosystem, target, local, member, "import")
            for line, local, target, member in binder.import_rows(self, file_path)
        ]
        parsed = self._parsed_files.get(file_path)  # type: ignore[attr-defined]
        spans = self._spans_for(file_path)  # type: ignore[attr-defined]
        ranges = sorted((start, end, sym_id) for sym_id, (start, end) in spans.items())
        # A member no source declares holds no written code. A construction keeps it: the reach
        # of a package counts a construction only from a function that an entry point reaches.
        declared = [s for s in (parsed.symbols if parsed else ()) if not s.is_synthesized]
        written = sorted((s.start_line, s.end_line, s.id) for s in declared)
        types: dict[str, list[Symbol]] = {}
        for s in declared:
            if s.kind in _TYPE_KINDS:
                types.setdefault(s.name, []).append(s)
        scopes: dict[tuple[int, bool], str] = {}
        for mention in parsed.type_mentions if parsed else ():
            if mention.kind in ("parameter", "variable"):
                continue  # a declaration, read by the binder's scope check
            at = (mention.line, mention.kind == "new")
            header = _header_holder(mention, types)
            scope = header.id if header else scopes.get(at)
            if scope is None:
                holders = ranges if at[1] else written
                scope = scopes[at] = _find_enclosing_symbol(mention.line, holders) or module_id
            # Outside every body, a top-level type's supertype sees no member type (JLS 6.3).
            top = header is not None and header.parent_name is None and mention.kind == "extends"
            read = binder.read_mention(self, file_path, module_id if top else scope, mention)
            if read is not None:
                kind = "type" if mention.kind == "member" else mention.kind
                out.append(_type_site(file_path, mention.line, scope, ecosystem, *read, kind))
        return out

    def _call_binding(
        self, file_path: str, call: CallSite, language: str
    ) -> tuple[NamedBinding, list[str]] | None:
        """The package import binding *call* goes through, and the attributes it
        reads past it (``linalg``, ``norm`` in ``np.linalg.norm()``)."""
        if call.receiver_name:
            segments = call.receiver_name.split(".")
            found = self._longest_bound_prefix(file_path, segments, call.line)
            if found is None:
                return None
            width, binding = found
            attributes = [*segments[width:], call.target_name]
        else:
            binding = self._proven_binding(file_path, call.target_name, call.line)
            # Calling a Python module is never valid; a CommonJS module may be a function.
            if binding is None or (binding.is_module_alias and language == "python"):
                return None
            attributes = []
        source = binding.source_file or ""
        if not source.startswith(_EXTERNAL_PREFIX):
            return None
        return binding, attributes

    def _runs_package(
        self, engine: Any, file_path: str, call: CallSite, binding: NamedBinding, ecosystem: str
    ) -> bool:
        """Whether the engine finds that *call* runs something of the package *binding* names."""
        module = (binding.source_file or "")[len(_EXTERNAL_PREFIX) :]
        if self._names_repo_code(ecosystem, module):
            return False
        if ecosystem == "npm" and self._mocked_away(file_path, module):
            return False
        return any(f"{name}.".startswith(f"{module}.") for name in engine.outside(file_path, call))

    def _mocked_away(self, file_path: str, module: str) -> bool:
        """Whether a test runner replaces *module* with a mock in *file_path*."""
        if module in self._mocked_specs(file_path):
            return True
        # A manual mock applies only under the runner, so production callers keep the package.
        return module in self._manual_mocks() and path_origin(file_path) == "test"

    def _mocked_specs(self, file_path: str) -> frozenset[str]:
        """Specifiers *file_path* mocks with ``jest.mock("m")`` and its kin."""
        cache: dict[str, frozenset[str]] | None = getattr(self, "_mocked_specs_by_file", None)
        if cache is None:
            cache = self._mocked_specs_by_file = {}
        specs = cache.get(file_path)
        if specs is None:
            parsed = self._parsed_files.get(file_path)  # type: ignore[attr-defined]
            starts = [
                c.start_byte
                for c in (parsed.calls if parsed else ())
                if c.receiver_name in _MOCK_RUNNERS and c.target_name in _MOCK_METHODS
            ]
            found: set[str] = set()
            if starts:
                data = source_bytes(file_path, parsed.file_info.abs_path, self._source_map)  # type: ignore[attr-defined]
                for start in starts:
                    m = _MOCK_SPEC.match(data, start)
                    # A factory handed the original keeps the package's real exports.
                    if (
                        m is None
                        or _FACTORY_TAKES_ORIGINAL.match(data, m.end())
                        or not _READABLE_FACTORY.match(data, m.end())
                    ):
                        continue
                    spec = m.group(2)
                    factory = data[m.end() : _call_end(data, m.end())]
                    if re.search(_ACTUAL_OF % re.escape(spec), factory) is None:
                        found.add(spec.decode("utf-8", "replace"))
            specs = cache[file_path] = frozenset(found)
        return specs

    def _manual_mocks(self) -> frozenset[str]:
        """The manual mocks of the repo (:func:`manual_mocks`)."""
        mocks = getattr(self, "_manual_mock_names", None)
        if mocks is None:
            mocks = self._manual_mock_names = manual_mocks(self._parsed_files)  # type: ignore[attr-defined]
        return mocks

    def _names_repo_code(self, ecosystem: str, module: str) -> bool:
        """Whether an unresolved specifier may still name the repo's own code.

        A path alias (``@/lib``, ``~/x``, ``#internal``, ``$lib``) or a module
        whose first segment is a top-level directory or module of the repo (or
        of its ``src/``) is first-party code the resolver did not place, never a
        package. Ceiling: an in-repo workspace package the resolver missed is
        not caught here.
        """
        if ecosystem == "npm" and (module.startswith(_ALIAS_PREFIXES) or module.startswith("@/")):
            return True
        return module_root(ecosystem, module) in self._repo_roots()

    def _repo_roots(self) -> frozenset[str]:
        """Top-level directory and module names of the repo and of its ``src/``."""
        roots = getattr(self, "_repo_root_names", None)
        if roots is None:
            roots = self._repo_root_names = repo_roots(self._parsed_files)  # type: ignore[attr-defined]
        return roots

    def _longest_bound_prefix(
        self, file_path: str, segments: list[str], line: int
    ) -> tuple[int, NamedBinding] | None:
        """The longest leading run of *segments* an import binds (``os.path`` in
        ``os.path.join``), as ``(segment count, binding)``."""
        for width in range(len(segments), 0, -1):
            binding = self._proven_binding(file_path, ".".join(segments[:width]), line)
            if binding is not None:
                return width, binding
        return None

    def _proven_binding(self, file_path: str, name: str, line: int) -> NamedBinding | None:
        """The import binding of *name* at *line*, unless the maps only guess at it."""
        local = self._import_maps.local_binding(file_path, name, line)  # type: ignore[attr-defined]
        if local is not None:
            binding, guessed = local
            return None if guessed else binding
        return self._import_bindings.get(file_path, {}).get(name)  # type: ignore[attr-defined]


def _call_end(data: bytes, pos: int) -> int:
    """The offset of the ``)`` closing the call whose arguments continue at *pos*.

    Ceiling: brackets inside strings and comments are counted too, so a
    factory holding an unbalanced one ends early or late; that only narrows or
    widens the text searched for ``requireActual``.
    """
    depth = 0
    for i in range(pos, len(data)):
        byte = data[i]
        if byte in b"([{":
            depth += 1
        elif byte in b")]}":
            if depth == 0:
                return i
            depth -= 1
    return len(data)


def _site(
    file_path: str,
    line: int,
    caller_id: str,
    ecosystem: str,
    binding: NamedBinding,
    attributes: list[str],
) -> ExternalCallSite:
    """The record for one proven package call."""
    if binding.is_module_alias:
        kind, path = "module", attributes
    elif binding.exported_name == "default":
        kind, path = "default", ["default", *attributes]
    else:
        kind, path = "named", [binding.exported_name or binding.local_name, *attributes]
    source = binding.source_file or ""
    module = source[len(_EXTERNAL_PREFIX) :]
    return ExternalCallSite(
        file_path=file_path,
        line=line,
        caller_symbol_id=caller_id,
        ecosystem=ecosystem,
        module=module,
        package=package_root(ecosystem, module),
        external_node=source,
        local_name=binding.local_name,
        symbol_path=".".join(path),
        binding=kind,  # type: ignore[arg-type]
    )


def _header_holder(mention: TypeMention, types: dict[str, list[Symbol]]) -> Symbol | None:
    if mention.header_of is None:
        return None
    # No type has the name of a type around it (JLS 8.1): name and line settle it.
    return symbol_at(types.get(mention.header_of, ()), mention.line)


def _type_site(
    file_path: str,
    line: int,
    caller_id: str,
    ecosystem: str,
    target: BoundType,
    local_name: str,
    member: str,
    kind: ExternalRefKind,
) -> ExternalCallSite:
    """The record for one reference to a non-repo type bound by name."""
    return ExternalCallSite(
        file_path=file_path,
        line=line,
        caller_symbol_id=caller_id,
        ecosystem=ecosystem,
        module=target.fqn,
        package=target.package,
        external_node=target.external_node,
        local_name=local_name,
        symbol_path=member,
        binding=target.binding,
        kind=kind,
    )


def _written_type(declared: str | None) -> str | None:
    """A declared type as a dotted name, generics dropped; None for a repo type
    id, an untyped ``var``, or an array, whose members are not its element's. A
    builtin the scan marked (``external:Thread``) is its name."""
    declared = external_type_name(declared) or declared
    if declared is None or "::" in declared or declared.endswith(("]", "...")):
        return None
    name = strip_type_arguments(declared).strip()
    if name == "var" or not all(part.isidentifier() for part in name.split(".")):
        return None
    return name


def _type_path(written: str) -> bool:
    """Whether a dotted receiver can only be a type: an optional package
    (lower-case segments), then type names alone (``Map.Entry``,
    ``java.util.Objects``), never a field (``System.out``, ``Foo.CONSTANT``).
    Ceiling: a field named like a type (``Config.Client``) reads as one."""
    head, *nested = written.removeprefix(java_package_of(written)).lstrip(".").split(".")
    if not head[:1].isupper():
        return False
    return all(part[:1].isupper() and not part.isupper() for part in nested)


def _type_receiver_kind(data: bytes, name_start: int) -> ExternalRefKind:
    """The kind of a call whose receiver names a type: ``call`` when the receiver
    before the method name at *name_start* ends in a bracket (``new X().m()``,
    ``((X) x).m()``, ``new X() { }.m()``), an instance. Ceiling: a comment before
    the dot hides the bracket, and the call reads as static."""
    before = data[max(0, name_start - 400) : name_start].rstrip()
    on_value = before.endswith(b".") and before[:-1].rstrip().endswith((b")", b"}"))
    return "call" if on_value else "static_call"
