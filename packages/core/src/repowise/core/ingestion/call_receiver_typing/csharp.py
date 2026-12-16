"""C# names of types outside the repository (``external_call_sites``).

The lookup itself is :class:`~..resolvers.dotnet.type_scope.FileScope`; this
mixin feeds it the repo's types and each project's usings, and reads what a
call or a member path does on the type bound.

A static member and an instance method are checked against the type catalog, so
``list.Where(..)``, an extension method, is never recorded as ``List<T>``'s.
A type only its package knows (one an alias or a full name spells) keeps its
static calls, which no extension method can answer, and no instance call.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from ...ids import is_external
from ..external_calls import BoundType, ExternalRefKind
from ..languages.receiver_types import external_type_name
from ..models import CallSite, Import, Symbol, TypeMention
from ..resolvers.dotnet.global_usings import sdk_implicit_usings
from ..resolvers.dotnet.msbuild import (
    MSBuildProject,
    SharedProps,
    SharedUsings,
    effective_properties,
    shared_build_usings,
)
from ..resolvers.dotnet.type_catalog import type_catalog
from ..resolvers.dotnet.type_scope import (
    Block,
    FileScope,
    ProjectScope,
    RepoType,
    RepoTypes,
    Scope,
    Usings,
    segments,
)
from ..return_types import declared_return_type
from ..symbol_identity import make_symbol_id, outer_scope
from ..type_names import bare_type_name, strip_type_arguments, type_argument_count
from ._shared import _TYPE_KINDS

if TYPE_CHECKING:
    from ..resolvers.dotnet.index import DotNetProjectIndex

_DOTNET_LANGUAGES = frozenset({"csharp", "vbnet", "fsharp"})
_TARGET_FRAMEWORKS = ("targetframework", "targetframeworks", "targetframeworkversion")
_LAST_LINE = 1 << 30

ImportRow = tuple[int, str, BoundType, str]


class _Using(NamedTuple):
    """One ``using`` directive; *alias* is empty for a plain one."""

    line: int
    target: str
    alias: str
    static: bool
    node: str


class _Classes(NamedTuple):
    """The repo types around a scope with their repo ancestors, and what they derive from."""

    ids: tuple[str, ...]
    names: frozenset[str]
    bases: tuple[str, ...]
    #: Whether a base is neither the repo's nor catalogued.
    unknown_base: bool


_NO_CLASSES = _Classes((), frozenset(), (), False)


class _CSharpFile(NamedTuple):
    """What binding one file's names needs, held while that file is resolved."""

    path: str
    scope: FileScope
    rows: tuple[ImportRow, ...]
    #: Names the file declares as type parameters.
    parameters: frozenset[str]
    #: Last names of the types the file writes with a qualifier.
    qualified: frozenset[str]
    #: ``(line, name)`` to the types constructed there, with their arity.
    constructed: dict[tuple[int, str], str]
    types: dict[tuple[str, str], BoundType | None]
    classes: dict[str, _Classes]


class CSharpTypeVisibility:
    """Which non-repo type a C# spelling names from a given scope."""

    _parsed_files: dict[str, Any]
    _symbols_by_id: dict[str, Symbol]

    # -- Entry points (``call_external.TYPE_BINDERS``) ---------------------

    def _csharp_import_rows(self, file_path: str) -> tuple[ImportRow, ...]:
        """One ``(line, local name, target, member)`` per ``using`` of non-repo code."""
        held = self._csharp_file(file_path)
        return held.rows if held is not None else ()

    def _csharp_external_type(
        self, file_path: str, scope_id: str, written: str
    ) -> BoundType | None:
        """The non-repo type *written* names where only a type can stand, or None."""
        held = self._csharp_file(file_path)
        if held is None or segments(written)[0] in held.parameters:
            return None
        key = (scope_id, written)
        if key not in held.types:
            held.types[key] = held.scope.bind(written, self._csharp_scope(held, scope_id))
        return held.types[key]

    def _csharp_mention(
        self, file_path: str, scope_id: str, mention: TypeMention
    ) -> tuple[BoundType, str, str] | None:
        """``(type, name as written, member)`` of one mention, or None."""
        if mention.kind == "member":
            return self._csharp_member_read(file_path, scope_id, mention.name)
        local = mention.name.partition("`")[0] if mention.name.count("`") == 1 else mention.name
        if mention.kind == "annotation" and not mention.name.endswith("Attribute"):
            # ``[Authorize]`` is ``AuthorizeAttribute``.
            found = self._csharp_external_type(file_path, scope_id, f"{mention.name}Attribute")
        else:
            found = self._csharp_external_type(file_path, scope_id, mention.name)
        if found is None:
            return None
        return found, local, "<init>" if mention.kind == "new" else ""

    def _csharp_call(
        self, file_path: str, call: CallSite
    ) -> tuple[BoundType, str, str, ExternalRefKind] | None:
        """``(type, receiver, method, kind)`` of a call on a non-repo type, or None.

        A construction is left to the mentions. Ceilings: a receiver typed with
        a keyword or one of the scan's ``builtin_types`` (``Task``, ``Uri``), a
        field path (``this.x.M()``) and a field another file declares.
        """
        held = self._csharp_file(file_path)
        if held is None or call.is_construction or call.argument_count is None:
            return None
        receiver = "".join((call.receiver_name or "").split())
        if not receiver:
            return self._csharp_static_import_call(held, call)
        caller_id = call.caller_symbol_id or ""
        declared = self._csharp_variable_type(held, caller_id, receiver, call.line)
        if declared is None or declared == receiver:
            # Not a variable, or one named as its type (``Encoding Encoding``).
            found = self._csharp_static_call(held, caller_id, receiver, call)
            if found is not None:
                return found
            declared = declared or held.constructed.get((call.line, receiver))
        if not declared:
            return None
        bound = self._csharp_external_type(file_path, caller_id, declared)
        if bound is None or not type_catalog().has_method(
            bound.fqn, call.target_name, call.argument_count, self._csharp_project(file_path).frames
        ):
            return None
        return bound, receiver, call.target_name, "call"

    # -- Calls and member paths --------------------------------------------

    def _csharp_variable_type(
        self, held: _CSharpFile, caller_id: str, receiver: str, line: int
    ) -> str | None:
        """The type name *receiver* is declared with, ``""`` for a variable whose
        type is not read, None for no variable."""
        head = receiver.partition(".")[0]
        declared, _scope, declared_in = self._receiver_type_and_scope(  # type: ignore[attr-defined]
            held.path, caller_id, "csharp", head, line
        )
        if declared is None:
            return "" if self._csharp_is_variable(held, caller_id, head) else None
        name = declared.partition("`")[0]
        readable = (
            head == receiver
            and declared_in == held.path
            and external_type_name(declared) is None  # an array
            and name.isidentifier()
            # The scan keeps the last name only, and ``A.Request r`` is no ``Request``.
            and name not in held.qualified
        )
        return declared if readable else ""

    def _csharp_is_variable(self, held: _CSharpFile, caller_id: str, name: str) -> bool:
        """Whether *name* is a local, a parameter, a type parameter, or a field
        or property of a type around the caller or of its repo ancestors, not
        named as its type."""
        if name in held.parameters or self._body_binds(held.path, caller_id, "csharp", name):  # type: ignore[attr-defined]
            return True
        for class_id in self._csharp_classes(held, caller_id).ids:
            member = self._symbols_by_id.get(make_symbol_id(class_id, name))
            if member is not None and member.kind not in (*_TYPE_KINDS, "method", "function"):
                return bare_type_name(declared_return_type(member.signature or "") or "") != name
        return False

    def _csharp_static_call(
        self, held: _CSharpFile, caller_id: str, receiver: str, call: CallSite
    ) -> tuple[BoundType, str, str, ExternalRefKind] | None:
        """``X.M(..)`` where *receiver* spells the non-repo type ``X`` and nothing more."""
        found = held.scope.bind_prefix(receiver, self._csharp_scope(held, caller_id))
        if found is None or found.used != len(segments(receiver)):
            return None
        catalog, fqn = type_catalog(), found.type.fqn
        if held.scope.is_catalogued(fqn) and not catalog.has_static(
            fqn, call.target_name, call.argument_count
        ):
            return None
        return found.type, receiver, call.target_name, "static_call"

    def _csharp_member_read(
        self, file_path: str, scope_id: str, path: str
    ) -> tuple[BoundType, str, str] | None:
        """``(type, its name as written, member)`` for a path reading a static
        member of a non-repo type (``HttpContext.Current``, ``HttpStatusCode.OK``)."""
        held = self._csharp_file(file_path)
        parts = path.split(".")
        if held is None or self._csharp_is_variable(held, scope_id, parts[0]):
            return None
        found = held.scope.bind_prefix(path, self._csharp_scope(held, scope_id))
        if found is None or found.used >= len(parts):
            return None
        member = parts[found.used]
        if held.scope.is_catalogued(found.type.fqn) and not type_catalog().has_static(
            found.type.fqn, member
        ):
            return None
        return found.type, ".".join(parts[: found.used]), member

    def _csharp_static_import_call(
        self, held: _CSharpFile, call: CallSite
    ) -> tuple[BoundType, str, str, ExternalRefKind] | None:
        """A bare ``M(..)`` that only a ``using static`` of a non-repo type can supply.

        A method of the types around the caller or of their bases wins, so an
        unknown base refuses. A type the catalog does not know answers only as
        the one ``using static`` left to.
        """
        name, count = call.target_name, call.argument_count or 0
        statics = held.scope.statics_at(call.line)
        if not statics:
            return None
        caller_id = call.caller_symbol_id or ""
        classes, catalog = self._csharp_classes(held, caller_id), type_catalog()
        if (
            classes.unknown_base
            or self._csharp_repo_method(held.path, classes, name)
            or self._body_binds(held.path, caller_id, "csharp", name)  # type: ignore[attr-defined]
            or any(
                catalog.has_static(base, name, count) or catalog.has_method(base, name, count)
                for base in classes.bases
            )
        ):
            return None
        bound = [held.scope.import_target(t, is_type=True) for t in statics]
        catalogued = [b for b in bound if b is not None and held.scope.is_catalogued(b.fqn)]
        holding = [b for b in catalogued if catalog.has_static(b.fqn, name, count)]
        if not holding and not (None in bound and name in self._global_symbols):  # type: ignore[attr-defined]
            holding = [b for b in bound if b is not None and b not in catalogued]
        return (holding[0], name, name, "static_call") if len(holding) == 1 else None

    def _csharp_repo_method(self, file_path: str, classes: _Classes, name: str) -> bool:
        """Whether the file or a type in *classes* declares something called *name*."""
        if any(
            self._symbol_paths_by_id[sym_id] == file_path  # type: ignore[attr-defined]
            for sym_id in self._global_symbols.get(name, ())  # type: ignore[attr-defined]
        ):
            return True
        return any(self._declares(class_id, name) is not None for class_id in classes.ids)  # type: ignore[attr-defined]

    # -- Scopes ------------------------------------------------------------

    def _csharp_scope(self, held: _CSharpFile, scope_id: str) -> Scope:
        symbol = self._symbols_by_id.get(scope_id)
        classes = self._csharp_classes(held, scope_id)
        return Scope(symbol.start_line if symbol is not None else 0, classes.names, classes.bases)

    def _csharp_classes(self, held: _CSharpFile, scope_id: str) -> _Classes:
        symbol = self._symbols_by_id.get(scope_id)
        if symbol is None:
            return _NO_CLASSES
        is_type = symbol.kind in _TYPE_KINDS
        class_id = scope_id if is_type else self._caller_class_id(scope_id)  # type: ignore[attr-defined]
        found = held.classes.get(class_id)
        if found is None:
            # Held empty first: binding a base asks for this class's own scope.
            held.classes[class_id] = _NO_CLASSES
            found = held.classes[class_id] = self._read_csharp_classes(held, class_id)
        return found

    def _read_csharp_classes(self, held: _CSharpFile, class_id: str) -> _Classes:
        around: list[str] = []
        while (
            symbol := self._symbols_by_id.get(class_id)
        ) is not None and symbol.kind in _TYPE_KINDS:
            around.append(class_id)
            class_id = outer_scope(class_id)
        ids = list(around)
        for outer in around:
            name = self._symbols_by_id[outer].name
            fragments = self._partial_fragments.get((held.path, name), ())  # type: ignore[attr-defined]
            ids += [make_symbol_id(path, name) for path in fragments if path != held.path]
            ids += self._ancestors_of(outer)  # type: ignore[attr-defined]
        names = {s.name for i in ids if (s := self._symbols_by_id.get(i)) is not None}
        own = {self._symbols_by_id[i].name for i in around}
        bases, unknown = [], False
        for heritage in self._parsed_files[held.path].heritage:
            if heritage.child_name not in own:
                continue
            bound = held.scope.bind(heritage.parent_name, Scope(heritage.line))
            if bound is not None and held.scope.is_catalogued(bound.fqn):
                bases.append(bound.fqn)
            elif heritage.kind == "extends" and heritage.parent_name not in names:
                unknown = True
        return _Classes(tuple(dict.fromkeys(ids)), frozenset(names), tuple(bases), unknown)

    # -- The file, its project and the repo --------------------------------

    def _csharp_file(self, file_path: str) -> _CSharpFile | None:
        """The file's lookup state, kept for one file at a time: the graph build
        asks file by file. None without a .NET project index."""
        held = getattr(self, "_csharp_file_held", None)
        if held is None or held.path != file_path:
            if self._dotnet_index is None:  # type: ignore[attr-defined]
                return None
            held = self._csharp_file_held = self._read_csharp_file(file_path)
        return held

    def _read_csharp_file(self, file_path: str) -> _CSharpFile:
        parsed = self._parsed_files[file_path]
        repo, catalog = self._csharp_repo_types(), type_catalog()
        usings = [u for imp in parsed.imports if (u := _read_using(imp)) is not None]
        spans = self._csharp_namespaces(file_path)
        own: dict[int, list[_Using]] = {}
        resolved = []
        for using in usings:
            at = max((i for i, (s, e, _) in enumerate(spans) if s <= using.line <= e), default=-1)
            around = spans[at][2] if at >= 0 else ""
            known = repo.prefixes | catalog.namespaces if around else frozenset()
            using = using._replace(target=_absolute_target(using.target, around, known))
            own.setdefault(at, []).append(using)
            resolved.append(using)
        scope = FileScope(
            catalog,
            repo,
            self._csharp_project(file_path),
            [Block(s, e, name, _usings_of(own.get(i, ()))) for i, (s, e, name) in enumerate(spans)],
            _usings_of(own.get(-1, ())),
            {u.target: u.node for u in resolved if u.node},
        )
        rows = []
        for using in resolved:
            target = scope.import_target(using.target, is_type=bool(using.alias or using.static))
            if target is not None:
                rows.append((using.line, using.alias or using.target, target, ""))
        mentions = parsed.type_mentions
        return _CSharpFile(
            file_path,
            scope,
            tuple(rows),
            frozenset(m.name for m in mentions if m.kind == "parameter"),
            frozenset(
                segments(m.name)[-1].partition("`")[0]
                for m in mentions
                if m.kind != "member" and "." in m.name
            ),
            {(m.line, m.name.partition("`")[0]): m.name for m in mentions if m.kind == "new"},
            {},
            {},
        )

    def _csharp_namespaces(self, file_path: str) -> list[tuple[int, int, str]]:
        """``(first line, last line, full name)`` of each namespace declaration,
        outer ones first. A file-scoped one runs to the end of the file."""
        cache: dict[str, list[tuple[int, int, str]]] = self._csharp_namespace_spans  # type: ignore[attr-defined]
        found = cache.get(file_path)
        if found is None:
            found = cache[file_path] = []
            modules = [s for s in self._parsed_files[file_path].symbols if s.kind == "module"]
            for symbol in sorted(modules, key=lambda s: (s.start_line, -s.end_line)):
                start, end = symbol.start_line, symbol.end_line
                if start == end and self._csharp_is_file_scoped(file_path, start):
                    end = _LAST_LINE
                around = [name for s, e, name in found if s <= start and end <= e]
                name = "".join(symbol.name.split())
                found.append((start, end, f"{around[-1]}.{name}" if around else name))
        return found

    def _csharp_is_file_scoped(self, file_path: str, line: int) -> bool:
        lines = self._lines_of(file_path)  # type: ignore[attr-defined]
        text = lines[line - 1] if line <= len(lines) else ""
        return "{" not in text.partition("//")[0].partition(";")[0]

    def _csharp_repo_types(self) -> RepoTypes:
        held = getattr(self, "_csharp_repo_types_held", None)
        if held is None:
            namespaces = frozenset(self._dotnet_index.namespace_map)  # type: ignore[attr-defined]
            prefixes = frozenset(
                ns.rsplit(".", depth)[0] for ns in namespaces for depth in range(ns.count(".") + 1)
            )
            answers: dict[str, tuple[RepoType, ...]] = {}

            def named(name: str) -> tuple[RepoType, ...]:
                if name not in answers:
                    answers[name] = tuple(dict.fromkeys(self._read_csharp_repo_types(name)))
                return answers[name]

            held = self._csharp_repo_types_held = RepoTypes(namespaces, prefixes, named)
        return held

    def _read_csharp_repo_types(self, name: str) -> Iterator[RepoType]:
        """Each repo declaration of *name*, written with its arity."""
        bare, _, arity = name.partition("`")
        for sym_id in self._global_symbols.get(bare, ()):  # type: ignore[attr-defined]
            symbol = self._symbols_by_id[sym_id]
            # A top-level delegate is indexed as a function.
            if symbol.language not in _DOTNET_LANGUAGES or symbol.kind not in (
                *_TYPE_KINDS,
                "function",
            ):
                continue
            if symbol.language != "csharp":
                yield RepoType(None, None)
            elif (symbol.type_parameter_count or 0) == int(arity or 0):
                path = self._symbol_paths_by_id[sym_id]  # type: ignore[attr-defined]
                outer = self._symbols_by_id.get(outer_scope(sym_id))
                spans = self._csharp_namespaces(path)
                around = [n for s, e, n in spans if s <= symbol.start_line <= e]
                owner = outer.name if outer is not None and outer.kind in _TYPE_KINDS else None
                yield RepoType(around[-1] if around else "", owner)
        index: DotNetProjectIndex = self._dotnet_index  # type: ignore[attr-defined]
        for path in index.type_map.get(bare, ()):
            # Declared in a file the index left out (generated, excluded).
            if path.relative_to(index.repo_path).as_posix() not in self._parsed_files:
                yield RepoType(None, None)

    def _csharp_project(self, file_path: str) -> ProjectScope:
        """What the file's project brings into scope, an empty one for no project."""
        index: DotNetProjectIndex = self._dotnet_index  # type: ignore[attr-defined]
        scopes: dict[Path | None, ProjectScope] | None = getattr(
            self, "_csharp_project_scopes", None
        )
        if scopes is None:
            scopes = self._csharp_project_scopes = self._read_csharp_projects(index)
        return scopes.get(index.file_to_project.get(index.repo_path / file_path), _NO_PROJECT)

    def _read_csharp_projects(self, index: DotNetProjectIndex) -> dict[Path | None, ProjectScope]:
        written: dict[Path, list[_Using]] = {}
        for path, parsed in self._parsed_files.items():
            if parsed.file_info.language != "csharp":
                continue
            shared = [i for i in parsed.imports if i.bindings and i.bindings[0].is_global]
            csproj = index.file_to_project.get(index.repo_path / path) if shared else None
            if csproj is not None:
                found = (_read_using(i) for i in shared)
                written.setdefault(csproj, []).extend(u for u in found if u is not None)
        props: SharedProps = {}
        shared_usings: SharedUsings = {}
        scopes: dict[Path | None, ProjectScope] = {}
        for csproj, project in index.projects.items():
            own = written.get(csproj, ())
            properties = effective_properties(project, index.repo_path, props)
            items = shared_build_usings(project, index.repo_path, shared_usings)
            scopes[csproj] = ProjectScope(
                _usings_of(own).merged(_msbuild_usings(project, properties, items)),
                {u.target: u.node for u in own if u.node},
                frozenset(project.package_references),
                type_catalog().frames_of(_target_frameworks(properties)),
            )
        return scopes


_NO_PROJECT = ProjectScope()


def _target_frameworks(properties: dict[str, str]) -> list[str]:
    """The literal target frameworks *properties* set."""
    for name in _TARGET_FRAMEWORKS:
        if value := properties.get(name):
            return [tfm for tfm in value.split(";") if tfm]
    return []


def _msbuild_usings(
    project: MSBuildProject, properties: dict[str, str], shared: Iterable[str]
) -> Usings:
    """The usings of the project's SDK, its ``<Using>`` items and those of *shared* build files."""
    special = project.static_usings | set(project.using_aliases.values())
    namespaces = set(shared) | (project.project_usings - special)
    namespaces |= sdk_implicit_usings(project.sdk, properties)
    return Usings(
        tuple(sorted(namespaces - project.removed_usings)),
        dict(project.using_aliases),
        tuple(sorted(project.static_usings)),
    )


def _usings_of(usings: Iterable[_Using]) -> Usings:
    usings = list(usings)
    return Usings(
        tuple(dict.fromkeys(u.target for u in usings if not u.alias and not u.static)),
        {u.alias: u.target for u in usings if u.alias},
        tuple(dict.fromkeys(u.target for u in usings if u.static)),
    )


def _read_using(imp: Import) -> _Using | None:
    """The directive *imp* was read from, None for one that names no plain type
    or namespace (``using Pair = (int, int);``)."""
    if not imp.bindings or imp.line is None:
        return None
    binding = imp.bindings[0]
    target = "".join(imp.module_path.split()).removeprefix("global::")
    if count := type_argument_count(target):
        target = f"{strip_type_arguments(target)}`{count}"
    if not all(part.partition("`")[0].isidentifier() for part in target.split(".")):
        return None
    resolved = imp.resolved_file or ""
    return _Using(
        imp.line,
        target,
        binding.local_name if binding.is_module_alias else "",
        binding.is_static_import,
        resolved if is_external(resolved) else "",
    )


def _absolute_target(target: str, around: str, known: frozenset[str]) -> str:
    """*target* from the global namespace: a ``using`` inside ``namespace A.B``
    may name ``A.B.C`` as ``C``."""
    head = target.partition(".")[0]
    while around:
        if f"{around}.{head}" in known:
            return f"{around}.{target}"
        around = around.rpartition(".")[0]
    return target
