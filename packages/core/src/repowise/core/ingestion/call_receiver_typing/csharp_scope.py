"""The repo's side of a C# name lookup: each file's usings and namespaces, the
types around a scope, and the repo's own types by namespace.

:class:`~..resolvers.dotnet.type_scope.FileScope` does the lookup; this mixin
builds one per file from the resolver's indexes.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from ..external_calls import BoundType
from ..models import Symbol, TypeMention
from ..parser.flow import library_header
from ..resolvers.dotnet.index import DotNetProjectIndex
from ..resolvers.dotnet.type_catalog import type_catalog, with_enclosing
from ..resolvers.dotnet.type_scope import Block, FileScope, RepoType, RepoTypes, Scope, segments
from ..resolvers.dotnet.usings import (
    Directive,
    ProjectImports,
    Usings,
    absolute_target,
    nodes_of,
    project_imports,
    read_directive,
    usings_of,
)
from ..symbol_identity import outer_scope
from ..type_engine.engine import TypeEngine
from ..type_engine.languages.csharp import CSharp
from ..type_engine.neighbours import neighbour_header
from ._shared import _TYPE_KINDS

if TYPE_CHECKING:
    from ..call_language_strategies import CallEngine

_DOTNET_LANGUAGES = frozenset({"csharp", "vbnet", "fsharp"})
_LAST_LINE = 1 << 30
_NO_PROJECT = ProjectImports()

#: ``(line, local name, target, member)``, as ``TypeBinder.import_rows`` gives them.
ImportRow = tuple[int, str, BoundType, str]


class _Classes(NamedTuple):
    """The repo types around a scope with their repo ancestors, and what they derive from."""

    ids: tuple[str, ...]
    names: frozenset[str]
    bases: tuple[str, ...]
    #: Whether a base class is neither the repo's nor catalogued.
    unknown_base: bool


_NO_CLASSES = _Classes((), frozenset(), (), False)


class _CSharpFile(NamedTuple):
    """What binding one file's names needs, held while that file is resolved."""

    path: str
    scope: FileScope
    rows: tuple[ImportRow, ...]
    target_frameworks: tuple[str, ...]
    #: Names the file declares as type parameters.
    parameters: frozenset[str]
    #: Local names a type could be misread from, to the lines declaring them.
    variables: dict[str, list[int]]
    #: Last names of the types the file writes with a qualifier.
    qualified: frozenset[str]
    #: ``(line, name)`` to the type constructed there, with its arity.
    constructed: dict[tuple[int, str], str]
    types: dict[tuple[str, str], BoundType | None]
    classes: dict[str, _Classes]


class CSharpScopes:
    """Per-file lookup state for C# names of types outside the repository."""

    def _csharp_file(self, file_path: str) -> _CSharpFile | None:
        """The file's lookup state, kept for one file at a time: the graph build
        asks file by file. None without a .NET project index."""
        held = getattr(self, "_csharp_file_held", None)
        if held is None or held.path != file_path:
            if self._dotnet_index is None:
                return None
            held = self._csharp_file_held = self._read_csharp_file(file_path)
        return held

    def _csharp_file_scope(self, file_path: str) -> FileScope:
        """The file's name lookup, one per file and build."""
        held: dict[str, FileScope] = self.__dict__.setdefault("_csharp_file_scopes", {})
        if file_path in held:
            return held[file_path]
        placed = self._csharp_directives(file_path)
        blocks = [
            Block(start, end, name, usings_of(d for at, d in placed if at == i))
            for i, (start, end, name) in enumerate(self._csharp_namespaces(file_path))
        ]
        made = held[file_path] = FileScope(
            type_catalog(),
            self._csharp_repo_types(),
            self._csharp_project(file_path),
            blocks,
            usings_of(d for at, d in placed if at < 0),
            nodes_of([directive for _, directive in placed]),
            lambda namespace: self._csharp_sees_namespace(file_path, namespace),
        )
        return made

    def _read_csharp_file(self, file_path: str) -> _CSharpFile:
        parsed = self._parsed_files[file_path]
        scope = self._csharp_file_scope(file_path)
        directives = [directive for _, directive in self._csharp_directives(file_path)]
        targets = ((d, scope.import_target(d.target, is_type=d.names_type)) for d in directives)
        rows = tuple((d.line, d.alias or d.target, t, "") for d, t in targets if t is not None)
        return _CSharpFile(
            file_path,
            scope,
            rows,
            self._csharp_project(file_path).target_frameworks,
            *_mentioned_names(parsed.type_mentions),
            {},
            {},
        )

    def _csharp_directives(self, file_path: str) -> list[tuple[int, Directive]]:
        """Each ``using`` of the file with its target in full, and the index of
        the namespace declaration holding it, -1 for none."""
        spans = self._csharp_namespaces(file_path)
        out = []
        for imp in self._parsed_files[file_path].imports:
            directive = read_directive(imp)
            if directive is None:
                continue
            at = max(
                (i for i, (s, e, _) in enumerate(spans) if s <= directive.line <= e), default=-1
            )
            around = spans[at][2] if at >= 0 else ""
            target = absolute_target(directive.target, around, self._csharp_holds)
            out.append((at, directive._replace(target=target)))
        return out

    def _csharp_holds(self, namespace: str, name: str) -> bool:
        """Whether *namespace* has a namespace, or a repo type, called *name*."""
        repo, inner = self._csharp_repo_types(), f"{namespace}.{name}"
        return (
            inner in repo.prefixes
            or inner in type_catalog().namespaces
            or repo.declares(namespace, name)
        )

    def _csharp_namespaces(self, file_path: str) -> list[tuple[int, int, str]]:
        """``(first line, last line, full name)`` of each namespace declaration,
        outer ones first. A file-scoped one runs to the end of the file."""
        found = self._csharp_namespace_spans.get(file_path)
        if found is None:
            found = self._csharp_namespace_spans[file_path] = []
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
        lines = self._lines_of(file_path)
        text = lines[line - 1] if line <= len(lines) else ""
        return "{" not in text.partition("//")[0].partition(";")[0]

    def _csharp_scope(self, held: _CSharpFile, scope_id: str) -> Scope:
        symbol = self._symbols_by_id.get(scope_id)
        classes = self._csharp_classes(held, scope_id)
        return Scope(symbol.start_line if symbol is not None else 0, classes.names, classes.bases)

    # -- The types around a scope ------------------------------------------

    def _csharp_classes(self, held: _CSharpFile, scope_id: str) -> _Classes:
        symbol = self._symbols_by_id.get(scope_id)
        if symbol is None:
            return _NO_CLASSES
        is_type = symbol.kind in _TYPE_KINDS
        class_id = scope_id if is_type else self._caller_class_id(scope_id)
        if class_id not in held.classes:
            held.classes[class_id] = self._read_csharp_classes(held, class_id)
        return held.classes[class_id]

    def _read_csharp_classes(self, held: _CSharpFile, class_id: str) -> _Classes:
        around = list(self._csharp_types_around(class_id))
        ids = [s.id for s in around]
        for symbol in around:
            fragments = self._partial_fragments.get((held.path, symbol.name), (held.path,))
            found = (self._only_type_in(path, symbol.name) for path in fragments)
            for fragment in (symbol.id, *(i for i in found if i is not None)):
                ids += [fragment, *self._ancestors_of(fragment)]
        names = {s.name for i in ids if (s := self._symbols_by_id.get(i)) is not None}
        bases, unknown = self._csharp_outside_bases(held, {s.name for s in around}, names)
        return _Classes(tuple(dict.fromkeys(ids)), frozenset(names), bases, unknown)

    def _csharp_outside_bases(
        self, held: _CSharpFile, own: set[str], names: set[str]
    ) -> tuple[tuple[str, ...], bool]:
        """The catalogued types the file's classes *own* derive from, and whether
        one has a base class that is neither catalogued nor among *names*."""
        bases, unknown = [], False
        for heritage in self._parsed_files[held.path].heritage:
            if heritage.child_name not in own:
                continue
            bound = held.scope.bind(heritage.parent_name, Scope(heritage.line))
            if bound is not None and held.scope.is_catalogued(bound.fqn):
                bases.append(bound.fqn)
            elif heritage.kind == "extends" and heritage.parent_name not in names:
                unknown = True
        return tuple(bases), unknown

    def _csharp_types_around(self, class_id: str) -> Iterator[Symbol]:
        """The type *class_id* and each one it is nested in."""
        symbol = self._symbols_by_id.get(class_id)
        while symbol is not None and symbol.kind in _TYPE_KINDS:
            yield symbol
            symbol = self._symbols_by_id.get(outer_scope(symbol.id))

    # -- The repo and its projects -----------------------------------------

    def _csharp_repo_types(self) -> RepoTypes:
        held = getattr(self, "_csharp_repo_types_held", None)
        if held is None:
            namespaces = frozenset(
                self._dotnet_index.namespace_map
                if self._dotnet_index is not None
                else (
                    name
                    for path, parsed in self._parsed_files.items()
                    if parsed.file_info.language == "csharp"
                    for _, _, name in self._csharp_namespaces(path)
                )
            )
            prefixes = with_enclosing(namespaces)
            answers: dict[str, tuple[RepoType, ...]] = {}

            def named(name: str) -> tuple[RepoType, ...]:
                if name not in answers:
                    bare, _, arity = name.partition("`")
                    found = (
                        *self._csharp_indexed_types(bare, int(arity or 0)),
                        *self._csharp_unindexed_types(bare),
                    )
                    answers[name] = tuple(dict.fromkeys(found))
                return answers[name]

            held = self._csharp_repo_types_held = RepoTypes(namespaces, prefixes, named)
        return held

    def _csharp_indexed_types(self, name: str, arity: int) -> Iterator[RepoType]:
        """Each type or top-level delegate (indexed as a function) the repo declares as *name*."""
        for sym_id in self._global_symbols.get(name, ()):
            symbol = self._symbols_by_id[sym_id]
            module = symbol.kind == "module" and symbol.language == "fsharp"
            if symbol.kind not in _TYPE_KINDS and symbol.kind != "function" and not module:
                continue
            if symbol.language != "csharp":
                if symbol.language in _DOTNET_LANGUAGES:
                    yield RepoType(None, None, name)
            elif (symbol.type_parameter_count or 0) == arity:
                yield self._csharp_placed(symbol)

    def _csharp_placed(self, symbol: Symbol) -> RepoType:
        """The namespace and outer type *symbol* is declared in."""
        spans = self._csharp_namespaces(self._symbol_paths_by_id[symbol.id])
        around = [name for start, end, name in spans if start <= symbol.start_line <= end]
        outer = next(self._csharp_types_around(outer_scope(symbol.id)), None)
        owner = outer.name if outer is not None else None
        return RepoType(around[-1] if around else "", owner, symbol.name)

    def _csharp_unindexed_types(self, name: str) -> Iterator[RepoType]:
        """One for each file declaring *name* that the index left out (generated, excluded)."""
        index: DotNetProjectIndex | None = self._dotnet_index
        if index is None:
            return
        for path in index.type_map.get(name, ()):
            if path.relative_to(index.repo_path).as_posix() not in self._parsed_files:
                yield RepoType(None, None, name)

    # -- The type engine ---------------------------------------------------

    def _csharp_engine(self) -> CallEngine:
        """The engine that answers every C# call (``_LanguageCallStrategies.engine``)."""
        return TypeEngine(
            CSharp(self._csharp_file_scope, self._csharp_home, self._csharp_homes_seen_from),
            library_header("csharp", "csharp.cs"),
            (
                (path, parsed.flow)
                for path, parsed in self._parsed_files.items()
                if parsed.file_info.language == "csharp" and parsed.flow is not None
            ),
            self._csharp_home,
            (
                (
                    path,
                    neighbour_header(
                        parsed.symbols,
                        frozenset(h.child_name for h in parsed.heritage),
                        self._dotnet_is_namespace,
                        self._dotnet_is_module,
                        marks_static=parsed.file_info.language == "vbnet",
                    ),
                )
                for path, parsed in sorted(self._parsed_files.items())
                if parsed.file_info.language in _DOTNET_LANGUAGES - {"csharp"}
            ),
        )

    def _dotnet_is_namespace(self, symbol: Symbol) -> bool:
        """Whether a ``module`` symbol is a namespace. F# has modules too, which C# sees
        as static classes."""
        if symbol.language != "fsharp":
            return True
        lines = self._lines_of(self._symbol_paths_by_id[symbol.id])
        text = lines[symbol.start_line - 1] if symbol.start_line <= len(lines) else ""
        return text.lstrip().startswith("namespace")

    def _dotnet_is_module(self, symbol: Symbol) -> bool:
        """Whether a type is a module of F# or VB.NET. The VB parser calls both a module
        and a class ``class``."""
        if symbol.kind != "class" or symbol.language != "vbnet":
            return symbol.kind == "module"
        lines = self._lines_of(self._symbol_paths_by_id[symbol.id])
        text = "\n".join(lines[symbol.start_line - 1 : symbol.end_line])
        # Attributes, modifiers and the keyword in front of the name.
        head = r"(?im)^[ \t]*(?:<.*>[ \t]*)?(?:\w+[ \t]+)*(class|module)[ \t]+\[?"
        written = re.search(rf"{head}{re.escape(symbol.name)}\b", text)
        return written is not None and written[1].lower() == "module"

    def _csharp_home(self, file_path: str) -> str:
        """The directory of the file's project, which keeps two projects' types of one
        full name apart; "" for a file of no project."""
        index: DotNetProjectIndex | None = self._dotnet_index
        if index is None:
            return ""
        return _home(index, index.repo_path / file_path)

    def _csharp_homes_seen_from(self, home: str) -> frozenset[str]:
        """The projects the project in *home* references, and those they do."""
        index: DotNetProjectIndex | None = self._dotnet_index
        if index is None:
            return frozenset()
        held: dict[str, frozenset[str]] = self.__dict__.setdefault("_csharp_seen_homes", {})
        if home not in held:
            pending = [p for p in index.projects if _directory(index, p) == home]
            seen = set(pending)
            while pending:
                new = index.referenced_projects(pending.pop()) - seen
                seen |= new
                pending += new
            held[home] = frozenset(_directory(index, p) for p in seen) - {home}
        return held[home]

    def _csharp_sees_namespace(self, file_path: str, namespace: str) -> bool:
        """Whether the file's project has or references code in the repo's *namespace*,
        or in one inside it. True where no project says."""
        home = self._csharp_home(file_path)
        if not home:
            return True
        homes: dict[str, set[str]] | None = getattr(self, "_csharp_namespace_homes", None)
        if homes is None:
            homes = self._csharp_namespace_homes = defaultdict(set)
            index: DotNetProjectIndex = self._dotnet_index
            for name, files in index.namespace_map.items():
                held = {_home(index, f) for f in files}
                for around in with_enclosing((name,)):
                    homes[around] |= held
        held = homes.get(namespace)
        return not held or not held.isdisjoint({home, "", *self._csharp_homes_seen_from(home)})

    def _csharp_project(self, file_path: str) -> ProjectImports:
        """What the file's project brings into scope, nothing for a file of no project."""
        index: DotNetProjectIndex | None = self._dotnet_index
        if index is None:
            shared = self._csharp_project_usings.get(file_path, ())
            return ProjectImports(Usings(tuple(sorted(shared))))
        projects: dict[Path, ProjectImports] | None = getattr(self, "_csharp_projects_held", None)
        if projects is None:
            parsed = self._parsed_files.items()
            projects = self._csharp_projects_held = project_imports(
                index, ((p, f.imports) for p, f in parsed if f.file_info.language == "csharp")
            )
        csproj = index.file_to_project.get(index.repo_path / file_path)
        return projects.get(csproj, _NO_PROJECT) if csproj is not None else _NO_PROJECT


def _home(index: DotNetProjectIndex, path: Path) -> str:
    """The directory of the project the file at *path* is of, "" for a file of none."""
    csproj = index.file_to_project.get(path)
    return _directory(index, csproj) if csproj is not None else ""


def _directory(index: DotNetProjectIndex, csproj: Path) -> str:
    return csproj.parent.relative_to(index.repo_path).as_posix()


def _mentioned_names(
    mentions: list[TypeMention],
) -> tuple[frozenset[str], dict[str, list[int]], frozenset[str], dict[tuple[int, str], str]]:
    """``_CSharpFile``'s *parameters*, *variables*, *qualified* and *constructed*,
    off the file's mentions."""
    types = [m for m in mentions if m.kind not in ("member", "parameter", "variable")]
    variables: dict[str, list[int]] = {}
    for mention in mentions:
        if mention.kind == "variable":
            variables.setdefault(mention.name, []).append(mention.line)
    for lines in variables.values():
        lines.sort()
    return (
        frozenset(m.name for m in mentions if m.kind == "parameter"),
        variables,
        frozenset(segments(m.name)[-1].partition("`")[0] for m in types if "." in m.name),
        {(m.line, m.name.partition("`")[0]): m.name for m in types if m.kind == "new"},
    )
