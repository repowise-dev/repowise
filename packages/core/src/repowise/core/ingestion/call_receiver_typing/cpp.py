"""C++ receiver typing: the class a method reads its fields from, and the callee it lands on."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Iterable, Iterator
from typing import NamedTuple

from tree_sitter import Node, Parser, Query

from ..languages.receiver_types import Declaration
from ..models import CallReceiver, CallSite, Symbol
from ..return_types import declared_return_type, normalize_return_type
from ..source_text import source_bytes
from ..type_names import (
    bare_type_name,
    scoped_type_segments,
    strip_type_arguments,
    unwrap_pointer_like,
)
from ._shared import _FUNCTION_KINDS, _TYPE_KINDS, _store_capped

# ``virtual void f() = 0;``, a trailing ``const``/``override`` included.
_PURE_VIRTUAL = re.compile(r"=\s*0\s*;")

# What follows a parameter list up to a trailing return type: ``) const
# noexcept -> T {``. Only a plain name is kept; the reader refuses the rest.
_TRAILING_RETURN = re.compile(
    r"(?:\s*(?:const|volatile|noexcept|override|final|&{1,2}))*\s*->\s*(?:const\s+)?"
    r"(?P<type>[A-Za-z_]\w*)\s*[*&]{0,2}\s*(?=[{;=]|$)"
)
_LINE_COMMENT = re.compile(r"//.*")
_BYTE_COMMENTS = re.compile(rb"//[^\n]*|/\*.*?\*/", re.S)
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/")
# What may sit between a chain link's ``)`` and the next link's name.
_CHAIN_HOP = re.compile(rb"\s*(?:\.|->)\s*(?:template\s+)?")
_CV_PREFIX = re.compile(r"^\s*(?:(?:const|volatile|typename|class|struct)\s+)+")
# A function-head macro the signature took for the return type (``JPH_INLINE``).
_HEAD_MACRO = re.compile(r"[A-Z][A-Z0-9]*_[A-Z0-9_]+")
# How far above a declaration its ``template <..>`` list is looked for.
_TEMPLATE_HEADER_LINES = 16
# A ``template <..>`` list, one nesting level, and the names it declares.
_TEMPLATE_LIST = re.compile(r"\btemplate\s*<((?:[^<>]|<[^<>]*>)*)>")
_TEMPLATE_PARAMETER = re.compile(r"\b(?:typename|class)\s*(?:\.\.\.\s*)?(\w+)")

# Alias facts are a few tuples per file, and a header is read again for every
# file that includes it, so they outlive the four-file source caches.
_CPP_FACT_FILES = 1024
# What may stand ahead of a name in a ``using``.
_QUALIFIER = r"(?:::\s*)?(?:\w+\s*::\s*)*"

# What may stand between a declaration's type and its name.
_DECLARATOR = r"\s*(?:[*&]+\s*)?(?:const\s+)?"

# An alias target once template arguments are dropped: ``A::B::C`` at most.
_ALIAS_TARGET = re.compile(r"(?:[A-Za-z_]\w*::)*[A-Za-z_]\w*")

# Matched in C rather than walked node by node in Python.
_CPP_FACT_PATTERNS = """
[(alias_declaration) (type_definition)] @alias
[(declaration) (field_declaration) (parameter_declaration) (optional_parameter_declaration)] @declaration
"""
_CPP_FACT_QUERY: list[Query] = []

# Words a declaration head may write right before a function's name that name no type.
_NO_RETURN_TYPE = frozenset(
    {"inline", "static", "virtual", "explicit", "constexpr", "friend", "extern", "return", "new"}
)


class _CppAlias(NamedTuple):
    name: str
    target: str | None
    scope: tuple[int, int] | None
    # The target as written, template arguments dropped, whatever the scope.
    written: str | None = None
    line: int = 0
    nested: bool = False


class _CppBinding(NamedTuple):
    name: str
    position: int
    line: int
    field: bool


class _CppFacts(NamedTuple):
    aliases: tuple[_CppAlias, ...] = ()
    declarations: tuple[_CppBinding, ...] = ()


# A file that declares no alias, left unparsed until its declarations are asked for.
_UNPARSED = _CppFacts()


class CppFieldOwners:
    """The class a C++ method body reads its fields from, and the callee a typed call lands on."""

    def _cpp_receiver_position(
        self, path: str, caller_id: str, name: str, type_name: str
    ) -> int | None:
        """Read a receiver's type where it was declared, before any body alias.

        Byte offsets distinguish parameters, aliases and calls on the same
        physical line. A field is read in its class, not in the calling method.
        ``None`` when the receiver is declared more than once and a scoped
        alias of its type could apply to either declaration.
        """
        facts = self._cpp_type_facts(path)
        # Only a namespace or body alias of this type depends on where it was read.
        if not any(a.scope is not None and a.name == type_name for a in facts.aliases):
            return 0
        owner, _ = self._typing_scope(path, caller_id, "cpp", name)
        spans = self._spans_for(path)
        found = _declared_in(facts.declarations, name, spans.get(owner, (1, 0)))
        if not found:
            _, class_id = self._field_owner(path, caller_id, "cpp")
            found = _declared_in(facts.declarations, name, spans.get(class_id, (1, 0)), fields=True)
        if not found:
            # A field an ancestor declares: the file's one field of that name.
            everywhere = _declared_in(facts.declarations, name, (1, sys.maxsize), fields=True)
            found = everywhere if len(everywhere) == 1 else []
        if len(found) > 1:
            return None
        return found[0] if found else 0

    def _cpp_aliased_type(self, file_path: str, name: str, position: int) -> str | None:
        """Follow a file-level C++ alias from its declaration's include scope.

        A chain is bounded to sixteen aliases; cycles, ambiguous declarations
        and qualified/external targets decline rather than borrowing a local
        class with the same bare name. A non-alias keeps the ordinary lookup.
        """
        seen: set[tuple[str, str]] = set()
        for _ in range(16):
            sites = self._cpp_alias_sites(file_path, name, position)
            if not sites:
                return self._cpp_chain_end(file_path, name, followed=bool(seen))
            if len(sites) != 1:
                return None
            path, target = sites[0]
            if target is None or (path, name) in seen:
                return None
            seen.add((path, name))
            file_path, name, position = path, target, 0
        return None

    def _cpp_alias_class(self, path: str, caller_id: str, name: str, position: int) -> str | None:
        """The one repository class a C++ alias *name* stands for, as a bare name.

        Read where the receiver was declared (*path*, byte *position*): the
        innermost alias in scope there, else a file- or namespace-level alias
        in a file *path* includes, directly or not. ``Outer::Inner`` follows the
        member alias the class ``Outer`` declares, and template arguments are
        dropped (``basic_string_view<char>`` is ``basic_string_view``). Every hop
        must agree on one target and the chain must end on the repository's
        only class of that name, declared where *path*'s includes reach. A
        namespace qualifier must be one that class's file opens. ``std::``, a
        template parameter of the caller or of the alias's class, an unknown
        qualifier or two candidates type nothing.
        """
        caller = self._symbols_by_id.get(caller_id)
        caller_path = self._symbol_paths_by_id.get(caller_id, path)
        head = scoped_type_segments(name)[0]
        if caller is None or self._cpp_template_parameter(caller, caller_path, head):
            return None
        reach = self._cpp_include_closure(path)
        # ``Outer::Alias`` as written starts at its first hop; otherwise an alias
        # scoped around the declaration, the caller's class, then file or namespace level.
        if "::" in name:
            target: tuple[str, str | None] | None = (path, name)
        elif self._cpp_scoped_alias_at(path, name, position):
            target = self._cpp_visible_alias(path, name, position)
        else:
            target = self._cpp_class_member_alias(path, caller, name)
            target = target or self._cpp_visible_alias(path, name, position)
        if target is None:
            return None
        reader = (caller_path, caller.start_line)
        for _ in range(16):
            if target is None or target[1] is None:
                return None
            found, target = self._cpp_alias_hop(target[0], target[1], reach, reader)
            if found is not None:
                return found or None
        return None

    def _cpp_scoped_alias_at(self, path: str, name: str, position: int) -> bool:
        """Does a body or class-body alias *name* of *path* enclose byte *position*?"""
        return any(
            a.name == name and a.scope is not None and a.scope[0] <= position < a.scope[1]
            for a in self._cpp_type_facts(path).aliases
        )

    def _cpp_class_member_alias(
        self, path: str, caller: Symbol, name: str
    ) -> tuple[str, str | None] | None:
        """``(file, written target)`` of the member alias *name* that *caller*'s class,
        else one of its bases, declares: what an out-of-line member body reads first.

        Ceiling: a body-local alias of the same name is not looked for ahead of it.
        """
        if not caller.parent_name:
            return None
        _, class_id = self._field_owner(path, caller.id, "cpp")
        if getattr(self._symbols_by_id.get(class_id), "kind", None) not in _TYPE_KINDS:
            return None
        for scope in ((class_id,), self._ancestors_of(class_id)):
            found: set[tuple[str, str | None]] = set()
            for type_id in scope:
                owner = self._symbols_by_id.get(type_id)
                file = self._symbol_paths_by_id.get(type_id)
                if owner is not None and file is not None:
                    found |= self._cpp_member_aliases(owner.name, name, frozenset({file}))
            if found:
                return found.pop() if len(found) == 1 else None
        return None

    def _cpp_alias_hop(
        self, path: str, written: str, reach: frozenset[str], reader: tuple[str, int]
    ) -> tuple[str | None, tuple[str, str | None] | None]:
        """One hop of ``_cpp_alias_class`` from the target *written* in *path*.

        ``(class, None)`` at the chain's end, with ``""`` for a refusal, else
        ``(None, next target)``. The class is the one *written* names as a
        class name would: the repository's only one, else the one
        ``_cpp_classes_meant`` leaves for *reader*.
        """
        *qualifiers, bare = scoped_type_segments(written)
        host = qualifiers[-1] if qualifiers else None
        if qualifiers[:1] == ["std"]:
            return "", None
        members = self._cpp_member_aliases(host, bare, reach) if host else set()
        if members:
            return None, members.pop() if len(members) == 1 else None
        declared = self._declared_types_named(bare)
        if declared:
            meant = self._cpp_classes_meant(declared, reach, reader)
            return (bare if self._cpp_qualified_class(meant, host) else ""), None
        return None, self._cpp_visible_alias(path, bare, 0, repo_wide=not qualifiers)

    def _cpp_classes_meant(
        self,
        declared: list[tuple[str, tuple[str, ...], int]],
        reach: frozenset[str],
        reader: tuple[str, int],
    ) -> list[tuple[str, tuple[str, ...], int]]:
        """The declarations of one class name that code at *reader* (file, line) can mean.

        One class needs no choosing. Several narrow to those the includes
        *reach*, else to those whose namespace encloses the reader: unqualified
        lookup only climbs outward, so ``shade::Vec`` is no ``Vec`` to code
        outside ``shade``. A ``using namespace`` of a dropped class's namespace
        in the reader's reach keeps them all. Ceiling: a namespace a macro
        opens is no symbol, so it reads as the global namespace on both sides;
        and an alias target is judged from the reader, not from where the alias
        was declared.
        """
        if len({identity for _, identity, _ in declared}) <= 1:
            return declared
        reached = [d for d in declared if d[0] in reach]
        if reached:
            return reached
        here = self._cpp_namespaces_at(*reader)
        kept, dropped = [], set()
        for entry in declared:
            chain = self._cpp_namespaces_at(entry[0], self._symbols_by_id[entry[1][0]].start_line)
            if here[: len(chain)] == chain:
                kept.append(entry)
            else:
                dropped.add(re.escape(chain[-1]))
        if not dropped:
            return kept
        spaces = "|".join(sorted(dropped))
        opened = self._cpp_uses(reader[0], rf"namespace\s+{_QUALIFIER}(?:{spaces})")
        return declared if opened else kept

    def _cpp_uses(self, path: str, named: str) -> bool:
        """Does *path*, or a file its includes reach, write ``using`` and what *named* matches?"""
        key = (path, named)
        if key not in self._cpp_namespace_directives:
            directive = re.compile(rf"\busing\s+{named}\s*;")
            self._cpp_namespace_directives[key] = any(
                directive.search(self._text_of(f)) for f in self._cpp_include_closure(path)
            )
        return self._cpp_namespace_directives[key]

    def _cpp_sees_namespace_of(self, sym_id: str, reader: tuple[str, int]) -> bool:
        """Does unqualified lookup at *reader* (file, line) climb to the namespace of *sym_id*?"""
        symbol = self._symbols_by_id[sym_id]
        chain = self._cpp_namespaces_at(self._symbol_paths_by_id[sym_id], symbol.start_line)
        if self._cpp_namespaces_at(*reader)[: len(chain)] == chain:
            return True
        space = _QUALIFIER + re.escape(chain[-1])
        return self._cpp_uses(
            reader[0], rf"(?:namespace\s+{space}|{space}\s*::\s*{re.escape(symbol.name)})"
        )

    def _cpp_namespaces_at(self, path: str, line: int) -> tuple[str, ...]:
        """The names of the C++ namespace blocks around *line* of *path*, outermost first."""
        blocks = self._cpp_file_namespaces.get(path)
        if blocks is None:
            parsed = self._parsed_files.get(path)
            blocks = self._cpp_file_namespaces[path] = sorted(
                (s.start_line, s.end_line, s.name)
                for s in (parsed.symbols if parsed else ())
                if s.kind == "module" and s.language == "cpp"
            )
        return tuple(
            part
            for start, end, name in blocks
            if start <= line <= end
            for part in scoped_type_segments(name)
        )

    def _cpp_qualified_class(
        self, declared: list[tuple[str, tuple[str, ...], int]], host: str | None
    ) -> bool:
        """Is *declared* one class, in a file that opens the namespace *host*?"""
        files = {file for file, _, _ in declared}
        if len({identity for _, identity, _ in declared}) != 1:
            return False
        if not host:
            return True
        # Ceiling: the qualifier is matched against the namespaces the class's
        # file opens, not the one that encloses the class.
        opened = re.compile(rf"\bnamespace\s+(?:\w+::)*{re.escape(host)}\b")
        return any(opened.search(self._text_of(f)) for f in files)

    def _cpp_visible_alias(
        self, path: str, name: str, position: int, *, repo_wide: bool = True
    ) -> tuple[str, str] | None:
        """``(file, written target)`` of the one alias *name* means at *position* in *path*.

        *repo_wide* lets an alias no include reaches answer, as a class name would.
        """
        in_scope = [
            a
            for a in self._cpp_type_facts(path).aliases
            if a.name == name and (a.scope is None or a.scope[0] <= position < a.scope[1])
        ]
        if not in_scope:
            key = (path, name, repo_wide)
            if key not in self._cpp_included_aliases:
                self._cpp_included_aliases[key] = self._cpp_included_alias(path, name, repo_wide)
            return self._cpp_included_aliases[key]
        innermost = max(a.scope[0] if a.scope else -1 for a in in_scope)
        return _one_site(
            (path, a.written if self._cpp_expandable(path, a) else None)
            for a in in_scope
            if (a.scope[0] if a.scope else -1) == innermost
        )

    def _cpp_included_alias(self, path: str, name: str, repo_wide: bool) -> tuple[str, str] | None:
        """``(file, written target)`` of the one file- or namespace-level alias
        *name* in a file *path* includes, directly or not."""
        # Ceiling: past the direct includes only a ``using`` is found (it is a
        # symbol); a deeper namespace-level ``typedef`` is not looked for.
        files = set(self._import_targets.get(path, ())) | {
            self._symbol_paths_by_id.get(sym_id)
            for sym_id in self._global_symbols.get(name, ())
            if self._symbols_by_id[sym_id].kind == "type_alias"
        }
        files.discard(path)
        sites = self._cpp_level_aliases(files & self._cpp_include_closure(path), name)
        if not sites and repo_wide:
            # Read as a class name is: the repository's one alias of that name.
            declared = {
                self._symbol_paths_by_id.get(sym_id)
                for sym_id in self._global_symbols.get(name, ())
                if self._symbols_by_id[sym_id].kind == "type_alias"
            }
            sites = self._cpp_level_aliases(declared - {path, None}, name)
        return _one_site(sites)

    def _cpp_level_aliases(
        self, files: Iterable[str | None], name: str
    ) -> list[tuple[str, str | None]]:
        """``(file, written target)`` of each file- or namespace-level alias *name* in *files*."""
        return [
            (other, a.written)
            for other in sorted(f for f in files if f)
            for a in self._cpp_type_facts(other).aliases
            if a.name == name and not a.nested
        ]

    def _cpp_member_aliases(
        self, host: str, name: str, reach: frozenset[str]
    ) -> set[tuple[str, str | None]]:
        """``(file, written target)`` for each alias *name* a class *host* in *reach* declares."""
        found: set[tuple[str, str | None]] = set()
        for path in sorted({path for path, _, _ in self._declared_types_named(host)} & reach):
            parsed = self._parsed_files.get(path)
            spans = [
                (s.start_line, s.end_line)
                for s in (parsed.symbols if parsed else ())
                if s.kind in _TYPE_KINDS and s.name == host
            ]
            found.update(
                (path, a.written if self._cpp_expandable(path, a) else None)
                for a in self._cpp_type_facts(path).aliases
                if a.name == name and a.nested and any(lo <= a.line <= hi for lo, hi in spans)
            )
        return found

    def _cpp_expandable(self, path: str, alias: _CppAlias) -> bool:
        """Does *alias* write a target that no class template around it declares as a parameter?"""
        if alias.written is None or not alias.nested:
            return alias.written is not None
        head = scoped_type_segments(alias.written)[0]
        parsed = self._parsed_files.get(path)
        return not any(
            s.kind in _TYPE_KINDS
            and s.start_line <= alias.line <= s.end_line
            and head in self._cpp_template_parameters(s.id)
            for s in (parsed.symbols if parsed else ())
        )

    def _cpp_alias_sites(
        self, file_path: str, name: str, position: int
    ) -> list[tuple[str, str | None]]:
        """``(file, target)`` for each alias of *name* visible from *file_path*.

        An alias in the file itself wins; otherwise each directly included
        file that binds the name is a candidate.
        """
        local = self._cpp_aliases_in(file_path, position)
        if name in local:
            return [(file_path, local[name])]
        included = set(self._import_targets.get(file_path, ())) - {file_path}
        return [
            (path, aliases[name])
            for path in sorted(included)
            if name in (aliases := self._cpp_aliases_in(path))
        ]

    def _cpp_chain_end(self, file_path: str, name: str, *, followed: bool) -> str | None:
        """A name no alias binds: kept as is, or, at the end of a chain, only
        when a class of that name is declared in a file *file_path* can see."""
        if not followed:
            return name
        paths = {file_path, *self._import_targets.get(file_path, ())}
        declared = self._declared_types_named(name)
        return name if any(path in paths for path, _, _ in declared) else None

    def _cpp_aliases_in(self, path: str, position: int = 0) -> dict[str, str | None]:
        """File bindings plus unsupported aliases visible at the type declaration.

        A file-scope alias in a file that also declares a class of that name
        is the other side of a preprocessor branch (``#if`` ``using weekday =
        std::chrono::weekday;`` ``#else`` ``class weekday``): the class keeps
        its ordinary lookup.
        """
        aliases: dict[str, str | None] = {}
        for alias in self._cpp_type_facts(path).aliases:
            if alias.scope is not None and not alias.scope[0] <= position < alias.scope[1]:
                continue
            if alias.scope is None and any(
                declared == path for declared, _, _ in self._declared_types_named(alias.name)
            ):
                continue
            aliases[alias.name] = alias.target if alias.name not in aliases else None
        return aliases

    def _cpp_type_facts(self, path: str, *, declarations: bool = False) -> _CppFacts:
        """Aliases and declaration positions, read once from syntax.

        A file with no alias is not parsed unless *declarations* asks for its
        declarations.
        """
        cached = self._cpp_type_aliases.get(path)
        if cached is not None and not (declarations and cached is _UNPARSED):
            return cached
        text = self._text_of(path)
        # Most files declare no alias; skip their second parse.
        wanted = declarations or "using" in text or "typedef" in text
        facts = _cpp_facts_of(text) if wanted else _UNPARSED
        _store_capped(self._cpp_type_aliases, path, facts, _CPP_FACT_FILES)
        return facts

    def _cpp_without_class_fields(
        self, path: str, declarations: tuple[Declaration, ...]
    ) -> tuple[Declaration, ...]:
        """*declarations* less the fields a class declared inside a function body holds.

        ``struct { Specs& specs; } handler{specs};`` in a function that takes
        ``Specs2& specs`` declares a member of the local class, not a second
        local, so it must not make the parameter's type ambiguous. A line that
        also declares a local of the name keeps both: the text scan cannot tell
        which of its two declarations is the field.
        """
        bindings = self._cpp_type_facts(path, declarations=True).declarations
        fields = {(d.name, d.line) for d in bindings if d.field}
        fields -= {(d.name, d.line) for d in bindings if not d.field}
        return tuple(d for d in declarations if (d.name, d.line) not in fields)

    def _field_owner(self, file_path: str, caller_id: str, language: str) -> tuple[str, str]:
        """``(file, class id)`` whose fields *caller_id* reads by bare name.

        The caller's own class, except for a C++ body defined out of line
        (``void Builder::Run() {..}`` in a ``.cc``): its class is declared in
        a header, so it is looked for there.
        """
        class_id = self._caller_class_id(caller_id)
        if language == "cpp" and class_id not in self._symbols_by_id:
            found = self._cpp_declaring_class(file_path, caller_id)
            if found is not None:
                return found
        return file_path, class_id

    def _cpp_declaring_class(self, file_path: str, caller_id: str) -> tuple[str, str] | None:
        """``(header, class id)`` an out-of-line method's class is declared in.

        Looked for in the caller's file and the files it includes directly,
        and taken only when exactly one of them declares one type of that
        name: two candidates leave the class unsettled, and a field read off
        the wrong one would type the receiver wrongly. Ceiling: the name is
        compared bare, so a namespace that only a transitive include tells
        apart is not seen.
        """
        caller = self._symbols_by_id.get(caller_id)
        owner = strip_type_arguments(caller.parent_name or "").strip() if caller else ""
        if not owner.isidentifier():
            return None
        key = (file_path, owner)
        if key not in self._cpp_declaring_classes:
            found = [
                (path, class_id)
                for path in (file_path, *sorted(self._import_targets.get(file_path, ())))
                if (class_id := self._defined_type_in(path, owner)) is not None
            ]
            self._cpp_declaring_classes[key] = found[0] if len(found) == 1 else None
        return self._cpp_declaring_classes[key]

    def _defined_type_in(self, path: str, name: str) -> str | None:
        """The one type *path* declares as *name*, unless only forward-declared."""
        class_id = self._only_type_in(path, name)
        symbol = self._symbols_by_id.get(class_id or "")
        return None if symbol is None or symbol.is_declaration else class_id

    def _cpp_call_assigned_type(
        self, file_path: str, site: CallSite | None, target: str, receiver: str | None
    ) -> str | None:
        """What ``auto x = target(..)`` makes ``x``, as a type id or a written name.

        A call bound to a function yields the type that function declares, read
        by ``_returned_type_id`` off its definition when a header declaration
        was bound; a repository-wide guess at the function is no evidence of
        it. Any other free call (a constructor, a class, a call nothing binds)
        builds a ``target``, read by name as ``target x(..)`` is.
        """
        resolved = None if site is None else self._resolve_one(file_path, site)
        callee = None if resolved is None else self._symbols_by_id.get(resolved.callee_id)
        if (
            callee is not None
            and callee.kind in _FUNCTION_KINDS
            and callee.name != bare_type_name(callee.parent_name or "")
        ):
            if "global" in resolved.origin:
                return None
            defined = self._decl_to_def.get(callee.id, callee.id)
            return self._returned_type_id(defined, False, site.argument_count)
        return target if receiver is None else None

    def _cpp_written_return(self, symbol: Symbol, path: str, written: str) -> str:
        """*written*, or for ``auto f(..) -> T`` the trailing ``T``, ``const``/``&``/``*`` dropped."""
        if written != "auto":
            return written
        header = " ".join(self._lines_of(path)[symbol.start_line - 1 : symbol.start_line + 3])
        opened = re.search(rf"\b{re.escape(symbol.name)}\s*\(", header)
        if opened is None:
            return written
        depth, index = 1, opened.end()
        while index < len(header) and depth:
            depth += {"(": 1, ")": -1}.get(header[index], 0)
            index += 1
        trailing = _TRAILING_RETURN.match(header, index)
        return trailing.group("type") if trailing else written

    def _cpp_returned_class_name(self, symbol: Symbol, path: str, written: str) -> str | None:
        """The class name *symbol*'s return type *written* means in its file, or None.

        One plain name, read off a trailing return type for ``auto f() -> T``.
        A template parameter of *symbol* or its class is none. A file-scope
        alias is followed; one scoped to a class or namespace (a member
        ``typedef``) is refused, since a same-named class elsewhere is not it.
        """
        name = self._cpp_written_return(symbol, path, written)
        if not name.isidentifier():
            return None
        if self._cpp_template_parameter(symbol, path, name):
            return None
        aliases = self._cpp_type_facts(path).aliases
        if any(alias.name == name and alias.scope is not None for alias in aliases):
            return None
        return self._cpp_aliased_type(path, name, 0)

    def _cpp_chain_return_class(self, callee_id: str, argument_count: int | None) -> str | None:
        """The repository class a C++ call to *callee_id* yields, as a bare name, or None.

        A constructor builds its class. Otherwise the declared return type,
        ``const``/``&``/``*`` dropped, read where the callee is declared: a
        template parameter of the callee or its class is no class, and an alias
        is followed to the one class it names (``using Vec3Arg = const Vec3;``).
        Overloads that disagree on the type type nothing.
        """
        symbol = self._symbols_by_id.get(callee_id)
        path = self._symbol_paths_by_id.get(callee_id)
        if symbol is None or path is None:
            return None
        if _builds_its_class(symbol):
            return symbol.name
        if self._overloads_disagree(symbol, path, argument_count):
            return None
        written = self._cpp_return_written(symbol, path)
        if not written or self._cpp_template_parameter(symbol, path, written):
            return None
        # An alias the callee's file writes outranks a same-named class elsewhere.
        aliased = any(a.name == written for a in self._cpp_type_facts(path).aliases)
        if self._declared_types_named(written) and not aliased:
            return written
        return self._cpp_alias_class(path, callee_id, written, 0)

    def _cpp_return_written(self, symbol: Symbol, path: str) -> str | None:
        """*symbol*'s return type as one plain name, read off its signature or declaration.

        A qualifier naming no repository type or namespace (``std::``, a
        library's) makes it a type the repository does not declare.
        """
        written = self._cpp_signature_return(symbol, path)
        if written is None:
            return None
        # A head macro is kept as the return type, or drops it (``static JPH_INLINE T f()``).
        if not written or self._cpp_is_head_macro(written):
            written = self._cpp_head_return(symbol, path) or ""
        return written if written.isidentifier() else None

    def _cpp_signature_return(self, symbol: Symbol, path: str) -> str | None:
        """The return name *symbol*'s signature writes, ``""`` for none, None for a foreign type."""
        raw = declared_return_type(symbol.signature or "") or ""
        if not raw:
            return ""
        written = normalize_return_type(raw, "cpp")
        if written is None or self._cpp_foreign_qualifier(raw):
            return None
        return self._cpp_written_return(symbol, path, written)

    def _cpp_is_head_macro(self, written: str) -> bool:
        """Is *written* macro-shaped (``JPH_INLINE``) and no repository type's name?"""
        return bool(_HEAD_MACRO.fullmatch(written)) and not self._declared_types_named(written)

    def _cpp_closes_onto(self, file_path: str, site: CallSite, call: CallSite) -> bool:
        """Is *site* the call whose ``)`` the ``.``/``->`` of *call* follows?

        ``A::make(B::make(0)).hit()`` holds two ``make`` sites left of ``hit``;
        only the outer one's argument list closes right before it. A site whose
        argument list cannot be found is not ruled out.
        """
        data = self._cpp_bytes_of(file_path)
        name = site.target_name.encode("utf-8")
        opened = data.find(b"(", site.start_byte, call.start_byte)
        # Offsets that do not land on the site's name were taken from other bytes.
        if opened < 0 or data[site.start_byte : site.start_byte + len(name)] != name:
            return True
        depth, index = 0, opened
        while index < call.start_byte:
            depth += {40: 1, 41: -1}.get(data[index], 0)
            index += 1
            if depth == 0:
                break
        return _CHAIN_HOP.fullmatch(data, index, call.start_byte) is not None

    def _cpp_handle_held(
        self, typing_file: str, file_path: str, call: CallSite, receiver: str, type_name: str
    ) -> str:
        """The class ``receiver->m()`` reaches through a repository handle, else *type_name*.

        ``RefConst<Shape> mShape; mShape->Center()`` calls ``Shape::Center``
        when ``RefConst`` is a class template whose own ``operator->`` returns
        its type parameter. The held type is the first template argument
        written where *typing_file* declares *receiver*; a dot call stays on
        the handle.
        """
        if not self._cpp_is_handle(type_name) or not self._cpp_arrow_call(file_path, call):
            return type_name
        return self._cpp_written_argument(typing_file, receiver, type_name) or type_name

    def _cpp_chain_held(
        self,
        file_path: str,
        call: CallSite,
        inner: CallReceiver,
        callee_id: str | None,
        caller_id: str,
    ) -> str | None:
        """The class ``a.b()->m()`` reaches when ``b()`` yields a handle, or None.

        ``b()`` returns ``Ref<Shape>`` or ``std::unique_ptr<Shape>``; or it is
        ``h.GetPtr()`` on a repository handle (a member returning its type
        parameter), ``p.get()`` on a ``std`` smart pointer or ``w.lock()`` on a
        ``std::weak_ptr``. The held type is the first template argument.
        """
        if not self._cpp_arrow_call(file_path, call):
            return None
        returned = self._cpp_returned_handle(callee_id) if callee_id is not None else None
        if returned is not None or inner.receiver_name is None:
            return returned
        return self._cpp_receiver_held(file_path, call, inner, callee_id, caller_id)

    def _cpp_receiver_held(
        self,
        file_path: str,
        call: CallSite,
        inner: CallReceiver,
        callee_id: str | None,
        caller_id: str,
    ) -> str | None:
        """The class ``h.GetPtr()``, ``p.get()`` or ``w.lock()`` yields, read off ``h``'s type."""
        receiver = inner.receiver_name or ""
        type_name, scope, typing_file = self._receiver_type_and_scope(
            file_path, caller_id, "cpp", receiver, call.line
        )
        if type_name is None:
            return None
        if callee_id is not None:
            if not (self._cpp_is_handle(type_name) and self._cpp_returns_parameter(callee_id)):
                return None
            return self._cpp_written_argument(typing_file, receiver, type_name)
        site = self._nested_receiver_site(file_path, call, inner, "cpp")
        if site is None or self._cpp_arrow_call(file_path, site):
            return None  # ``p->get()`` is the held class's own ``get``
        typed = (type_name, scope, typing_file)
        return self._cpp_std_handle_held(file_path, site, caller_id, typed)

    def _cpp_std_handle_held(
        self, file_path: str, site: CallSite, caller_id: str, typed: tuple[str, str, str]
    ) -> str | None:
        """What ``w.lock()`` on a ``std::weak_ptr`` or ``p.get()`` on a smart pointer holds."""
        type_name, scope, typing_file = typed
        receiver = site.receiver_name or ""
        if site.target_name == "lock" and type_name == "weak_ptr":
            return self._cpp_written_argument(typing_file, receiver, type_name)
        if site.target_name != "get":
            return None
        unwrapped = self._means_the_wrapper(file_path, caller_id, "cpp", site, receiver, scope)
        return type_name if unwrapped else None

    def _cpp_returned_handle(self, callee_id: str) -> str | None:
        """``Shape`` for a callee declared to return ``Ref<Shape>`` or ``shared_ptr<Shape>``."""
        symbol = self._symbols_by_id.get(callee_id)
        path = self._symbol_paths_by_id.get(callee_id)
        if symbol is None or path is None:
            return None
        lines = self._lines_of(path)[symbol.start_line - 1 : symbol.start_line + 1]
        header = _BLOCK_COMMENT.sub(" ", " ".join(_LINE_COMMENT.sub("", line) for line in lines))
        written = re.search(
            rf"\b((?:\w+\s*::\s*)*)(\w+)\s*<\s*(?:const\s+)?((?:\w+\s*::\s*)*\w+)\s*"
            rf"(?:,[^;{{}}()]*)?>"
            rf"\s*(?:const\b\s*)?&?\s*(?:\w+\s*::\s*)*{re.escape(symbol.name)}\s*\(",
            header,
        )
        if written is None:
            return None
        qualifier, head, held = (written.group(i) for i in (1, 2, 3))
        if self._cpp_foreign_qualifier(held):
            return None
        std_handle = qualifier.replace(" ", "") in ("", "std::") and (
            unwrap_pointer_like(f"{head}<{held}>") is not None
        )
        handle = std_handle or (not qualifier and self._cpp_is_handle(head))
        return bare_type_name(held) if handle else None

    def _cpp_returns_parameter(self, callee_id: str) -> bool:
        """Does a class template's member return the class's type parameter (``T* GetPtr()``)?"""
        from . import _enclosing_id  # the package imports this module

        symbol = self._symbols_by_id.get(callee_id)
        raw = declared_return_type(symbol.signature or "") if symbol is not None else None
        if not raw:
            return False
        parameters = self._cpp_template_parameters(_enclosing_id(callee_id))
        return normalize_return_type(raw, "cpp") in parameters

    def _cpp_is_handle(self, type_name: str) -> bool:
        """Is *type_name* the one repo class template whose ``operator->`` yields its parameter?

        Ceiling: only a template with one type parameter, whose argument is
        read as the first one written.
        """
        cached = self._cpp_handles.get(type_name)
        if cached is not None:
            return cached
        types = {identity[0] for _, identity, _ in self._declared_types_named(type_name)}
        found = False
        if len(types) == 1:
            class_id = types.pop()
            parameters = self._cpp_template_parameters(class_id)
            arrow = self._declares(class_id, "operator ->") or self._declares(
                class_id, "operator->"
            )
            symbol = self._symbols_by_id.get(arrow or "")
            if symbol is not None and len(parameters) == 1:
                raw = declared_return_type(symbol.signature or "")
                found = bool(raw) and normalize_return_type(raw, "cpp") in parameters
        self._cpp_handles[type_name] = found
        return found

    def _cpp_arrow_call(self, file_path: str, call: CallSite) -> bool:
        """Is *call* written ``x->m()``? Read from the source bytes before its name."""
        data = self._cpp_bytes_of(file_path)
        name = call.target_name.encode("utf-8")
        if data[call.start_byte : call.start_byte + len(name)] != name:
            return False
        before = data[max(call.start_byte - 256, 0) : call.start_byte]
        before = _BYTE_COMMENTS.sub(b" ", before)
        return before.rstrip().endswith(b"->")

    def _cpp_written_argument(self, path: str, receiver: str, head: str) -> str | None:
        """The one first template argument *path* writes in ``head<Arg..> receiver``.

        Only a handle or a reference to one: where *path* also declares
        ``head<Arg>* receiver``, a pointer whose arrow reaches the handle's own
        members, the name types nothing. Ceiling: the whole file is read, not
        the receiver's scope.
        """
        key = (path, head, receiver)
        if key not in self._cpp_written_arguments:
            declared = re.compile(
                rf"\b{re.escape(head)}\s*<\s*(?:const\s+)?((?:\w+\s*::\s*)*\w+)\s*"
                rf"(?:,[^;{{}}()<>*]*)?>\s*(?:const\b\s*)?(?:([&*])\s*)?"
                rf"(?:const\b\s*)?\b{re.escape(receiver)}\b"
            )
            matches = list(declared.finditer(self._text_of(path)))
            held = {m.group(1) for m in matches}
            pointer = any(m.group(2) == "*" for m in matches)
            one = held.pop() if len(held) == 1 and not pointer else None
            if one is not None and self._cpp_foreign_qualifier(one):
                one = None
            self._cpp_written_arguments[key] = bare_type_name(one) if one else None
        return self._cpp_written_arguments[key]

    def _cpp_bytes_of(self, file_path: str) -> bytes:
        """*file_path*'s raw bytes, the ones call-site offsets count."""
        data = self._cpp_source_bytes.get(file_path)
        if data is None:
            parsed = self._parsed_files.get(file_path)
            abs_path = parsed.file_info.abs_path if parsed else file_path
            data = source_bytes(file_path, abs_path, self._source_map)
            _store_capped(self._cpp_source_bytes, file_path, data, _CPP_FACT_FILES // 64)
        return data

    def _cpp_foreign_qualifier(self, written: str) -> bool:
        """Does *written* (``ns::T<..>``) carry a qualifier no repository type or namespace has?"""
        plain = _CV_PREFIX.sub("", strip_type_arguments(written)).rstrip(" *&")
        *qualifiers, _ = scoped_type_segments(plain)
        if not qualifiers:
            return False
        host = bare_type_name(qualifiers[-1])
        return not (self._cpp_names_type(host) or self._cpp_namespaces_named(host))

    def _cpp_scope_misses(self, call: CallSite, callee_id: str) -> bool:
        """Is *callee_id* a member of a class other than the one *call*'s qualifier names?

        ``Vec3::make()`` may reach the flat tiers before the qualifier is read,
        and a same-file ``Quat::make`` must not type the chain built on it.
        """
        callee = self._symbols_by_id.get(callee_id)
        scope = bare_type_name(call.scope_name or "")
        if not scope or callee is None or callee.language != "cpp" or not callee.parent_name:
            return False
        return self._cpp_names_type(scope) and bare_type_name(callee.parent_name) != scope

    def _cpp_head_return(self, symbol: Symbol, path: str) -> str | None:
        """The type written right before *symbol*'s name where it is declared.

        ``JPH_INLINE Vec3 GetAxisX() const`` gives ``Vec3``: the head macro the
        signature kept is skipped. Template arguments, ``const``, ``*`` and
        ``&`` are dropped; another macro-shaped or keyword head gives None.
        """
        lines = self._lines_of(path)[symbol.start_line - 1 : symbol.start_line + 1]
        header = _BLOCK_COMMENT.sub(" ", " ".join(_LINE_COMMENT.sub("", line) for line in lines))
        written = re.search(
            rf"\b([A-Za-z_]\w*)\s*(?:<[^;{{}}()]*>)?\s*(?:const\b\s*)?[*&]*\s*"
            rf"(?:[A-Za-z_]\w*\s*::\s*)*{re.escape(symbol.name)}\s*\(",
            header,
        )
        if written is None:
            return None
        name = written.group(1)
        if _HEAD_MACRO.fullmatch(name) or name in _NO_RETURN_TYPE:
            return None
        return name

    def _cpp_chain_head_class(self, file_path: str, inner: CallReceiver) -> str | None:
        """The class a chain head ``T(args)`` builds when no constructor was chosen.

        Two constructors fitting the argument count leave the call unbound, but
        either one builds a ``T``, the one class of that name *file_path* sees.
        """
        if inner.receiver_name is not None:
            return None
        found = self._cpp_chain_type(inner.target_name, file_path, None)
        return inner.target_name if found is not None else None

    def _cpp_chain_type(
        self, type_name: str, file_path: str, callee_id: str | None
    ) -> tuple[str, bool, bool] | None:
        """``(type id, reached, unique)`` for the class a C++ chain value of *type_name* has.

        The repository's one class of that name, or else the one the includes
        of the calling file or of the inner callee's file reach (*reached*): a
        header such as an ``.inl`` body relies on its includer for its types,
        so the callee's own reach counts too. *unique* says no other class
        shares the name. Two reached candidates, or none of several, type nothing.
        """
        types = {identity[0] for _, identity, _ in self._declared_types_named(type_name)}
        closures = [self._cpp_include_closure(file_path)]
        callee_path = self._symbol_paths_by_id.get(callee_id or "")
        if callee_path is not None:
            closures.append(self._cpp_include_closure(callee_path))
        reached = {t for t in types if any(self._symbol_paths_by_id.get(t) in c for c in closures)}
        if len(types) == 1:
            type_id = next(iter(types))
            return type_id, type_id in reached, True
        return (reached.pop(), True, False) if len(reached) == 1 else None

    def _cpp_template_parameter(self, symbol: Symbol, path: str, name: str) -> bool:
        """Does a ``template <..>`` list of *symbol* or its class declare *name*?"""
        from . import _enclosing_id  # the package imports this module

        lines = self._lines_of(path)
        owner = self._symbols_by_id.get(_enclosing_id(symbol.id))
        for declared in (symbol, owner):
            if declared is None or declared.language != "cpp":
                continue
            # Ceiling: a parameter list opening more than this many lines up is unseen.
            start = max(declared.start_line - _TEMPLATE_HEADER_LINES, 0)
            header = " ".join(lines[start : declared.start_line])
            if any(
                name in _TEMPLATE_PARAMETER.findall(listed)
                for listed in _TEMPLATE_LIST.findall(header)
            ):
                return True
        return False

    def _cpp_reached_method(
        self, path: str, call: CallSite, caller_id: str, bare: str
    ) -> tuple[str, str] | None:
        """The method of the one class *bare* that the includes reach, directly or not.

        Two same-named classes (a platform port beside an example port) refuse
        the repository-wide tier, though only one is in reach. Reach is what
        either the file that typed the receiver or the calling file includes: a
        header may only forward-declare the class its caller includes. A
        qualifier written on the receiver's type must be a namespace that
        class's file opens, and the method must be one the class declares.
        """
        if bare in self._externally_bound_names(path):
            return None
        caller_path = self._symbol_paths_by_id.get(caller_id, path)
        reach = self._cpp_include_closure(path) | self._cpp_include_closure(caller_path)
        declared = self._declared_types_named(bare)
        caller = self._symbols_by_id.get(caller_id)
        if len({identity for _, identity, _ in declared}) > 1 and caller is not None:
            declared = self._cpp_classes_meant(declared, reach, (caller_path, caller.start_line))
        else:
            declared = [d for d in declared if d[0] in reach]
        host = self._cpp_written_qualifier(path, call.receiver_name or "", bare)
        if host == "" or not self._cpp_qualified_class(declared, host):
            return None
        own = f"{declared[0][1][0]}::"
        methods = self._global_methods.get((bare, call.target_name), ())
        found = self._collapse_declarations([s for _, s in methods if s.startswith(own)])
        return (found.pop(), "import") if len(found) == 1 else None

    def _cpp_written_scope(self, path: str, receiver: str, bare: str) -> str | None:
        """Every qualifier *path* writes on *bare* where it declares *receiver* (``a::b``).

        None when the declarations write it bare, disagree or are not found.
        """
        if not receiver.isidentifier():
            return None
        text = self._text_of(path)
        type_name = re.escape(bare)
        bare_too = re.search(
            rf"{type_name}(?<=\b{type_name})(?<!::{type_name})(?<!:\s{type_name})\b"
            rf"{_DECLARATOR}\b{re.escape(receiver)}\b",
            text,
        )
        if bare_too is not None:
            return None
        found = set(_written_qualifiers(text, receiver, bare, only_qualified=True))
        return found.pop() if len(found) == 1 else None

    def _cpp_written_qualifier(self, path: str, receiver: str, bare: str) -> str | None:
        """The last qualifier *path* writes on *bare* where it declares *receiver*.

        None when every declaration writes the type bare (or none is found),
        ``""`` when they disagree.
        """
        if not receiver.isidentifier():
            return ""
        written = _written_qualifiers(self._text_of(path), receiver, bare)
        hosts = {scope.rpartition("::")[2] or None for scope in written}
        return hosts.pop() if len(hosts) == 1 else (None if not hosts else "")

    def _typed_callee(self, sym_id: str, caller_id: str) -> str | None:
        """The callee a typed receiver's method *sym_id* stands for, or None.

        A C/C++ header declaration paired with the caller's own body is a
        recursive call. An unpaired one is the callee only as a pure virtual,
        which no body defines. Any other has a body the pairing could not
        settle (platform variants, a generated source beside its template, a
        definition the parse lost), and the declaration is not that body.
        A self call is left to ``resolve_file``, which decides on those.
        """
        symbol = self._symbols_by_id.get(sym_id)
        if symbol is None or not symbol.is_declaration or symbol.language not in ("c", "cpp"):
            return sym_id
        defined = self._decl_to_def.get(sym_id)
        if defined is not None:
            return caller_id if defined == caller_id else sym_id
        pure = self._pure_virtuals.get(sym_id)
        if pure is None:
            path = self._symbol_paths_by_id.get(sym_id, "")
            pure = self._pure_virtuals[sym_id] = _is_pure(self._text_of(path).splitlines(), symbol)
        return sym_id if pure else None

    def _pure_virtual_names(self) -> frozenset[str]:
        """Method names a C/C++ pure virtual declares and no body defines, built once.

        Those are the only bodiless names a member call may reach: a plain
        declaration nothing defines is no callee (see ``_typed_callee``), so
        admitting its name would let a receiver-name match land on it.
        """
        if self._pure_virtual_name_set is None:
            names: set[str] = set()
            for path, parsed in self._parsed_files.items():
                candidates = [
                    sym
                    for sym in parsed.symbols
                    if sym.is_declaration
                    and sym.parent_name
                    and sym.language in ("c", "cpp")
                    and sym.name not in self._global_symbols
                    and sym.name not in names
                ]
                lines = self._text_of(path).splitlines() if candidates else []
                names.update(sym.name for sym in candidates if _is_pure(lines, sym))
            self._pure_virtual_name_set = frozenset(names)
        return self._pure_virtual_name_set


def _written_qualifiers(
    text: str, receiver: str, bare: str, *, only_qualified: bool = False
) -> Iterator[str]:
    """The scope (``a::b``, or ``""``) of each *bare* that *text* declares *receiver* with.

    Each place the type's name stands is found first and read from there, back
    for the scope and on for the receiver: a pattern that starts at the scope
    is tried at every word of the file.
    """
    type_name = re.escape(bare)
    names = re.compile(rf"{type_name}(?<=\b{type_name})\b")
    declares = re.compile(rf"(?:\s*<[^;{{}}]*?>)?{_DECLARATOR}\b{re.escape(receiver)}\b")
    start = end = 0
    while start <= len(text) and (name := names.search(text, start)) is not None:
        start = name.start() + 1
        if only_qualified and _qualifier_before(text, end, name.start()) is None:
            continue
        declared = declares.match(text, name.end())
        if declared is not None:
            yield _scope_before(text, end, name.start())
            start = end = declared.end()


def _scope_before(text: str, start: int, end: int) -> str:
    """The ``a::b`` written right before *end* and not before *start*, without spaces."""
    names: list[str] = []
    while (span := _qualifier_before(text, start, end)) is not None:
        names.append(text[slice(*span)])
        end = span[0]
    return "::".join(reversed(names))


def _qualifier_before(text: str, start: int, end: int) -> tuple[int, int] | None:
    """Where the name of a ``name ::`` right before *end* stands, not before *start*."""
    colons = _skip_back(text, start, end, str.isspace)
    if not text.endswith("::", start, colons):
        return None
    end = _skip_back(text, start, colons - 2, str.isspace)
    begin = _skip_back(text, start, end, _in_word)
    return (begin, end) if begin < end else None


def _skip_back(text: str, start: int, end: int, skipped: Callable[[str], bool]) -> int:
    """*end* moved back over every *skipped* character, not before *start*."""
    while end > start and skipped(text[end - 1]):
        end -= 1
    return end


def _in_word(char: str) -> bool:
    return char.isalnum() or char == "_"


def _builds_its_class(symbol: Symbol) -> bool:
    """Is a call to *symbol* a type conversion or a constructor, yielding the class it names?"""
    if symbol.kind in _TYPE_KINDS:
        return True
    return symbol.kind == "method" and symbol.name == bare_type_name(symbol.parent_name or "")


def _one_site(sites: Iterable[tuple[str, str | None]]) -> tuple[str, str] | None:
    """The first site, when every one writes the same expandable target."""
    found = sorted(set(sites), key=lambda site: (site[0], site[1] or ""))
    if len({written for _, written in found}) != 1 or found[0][1] is None:
        return None
    return found[0]


def _declared_in(
    declarations: tuple[_CppBinding, ...], name: str, span: tuple[int, int], *, fields: bool = False
) -> list[int]:
    """Byte positions where *name* is declared within the line *span*."""
    start, end = span
    return [
        d.position for d in declarations
        if d.name == name and start <= d.line <= end and (d.field or not fields)
    ]


def _cpp_facts_of(text: str) -> _CppFacts:
    """Parse *text* and collect its aliases and named declarations."""
    # Local import: the parser also imports the receiver-typing modules.
    from ..lang_helpers.source_prep import prepare_cpp_source
    from ..parser import _get_language
    from ..parser_helpers import _run_query

    language = _get_language("cpp")
    if language is None:
        return _CppFacts()
    if not _CPP_FACT_QUERY:
        _CPP_FACT_QUERY.append(Query(language, _CPP_FACT_PATTERNS))
    # The bytes the parser reads: a class-head macro (``class API Foo {``) blanked.
    root = Parser(language).parse(prepare_cpp_source(text.encode("utf-8"))).root_node
    aliases: list[_CppAlias] = []
    declarations: list[_CppBinding] = []
    for match in _run_query(_CPP_FACT_QUERY[0], root):
        aliases.extend(a for a in map(_cpp_alias, match.get("alias", ())) if a is not None)
        for node in match.get("declaration", ()):
            declarations.extend(_cpp_declarations(node))
    return _CppFacts(tuple(aliases), tuple(declarations))


def _cpp_alias(node: Node) -> _CppAlias | None:
    """A plain alias and its safe target; unsupported aliases still bind their name.

    *node* is an ``alias_declaration`` or ``type_definition`` capture.
    """
    key, target, expandable = _cpp_alias_parts(node)
    if key is None or key.type != "type_identifier" or target is None:
        return None
    # ``typedef struct { ... } S`` defines a class already held in the index.
    if target.child_by_field_name("body") is not None:
        return None
    name = key.text.decode("utf-8")
    written = strip_type_arguments(target.text.decode("utf-8")).strip()
    # Namespaces and local scopes are not preserved in the class index. Do
    # not flatten their aliases or qualified targets into file scope.
    scope = _cpp_alias_scope(node)
    full = written.removeprefix("typename ").removeprefix("::")
    if not expandable or node.has_error or _names_template_parameter(node, full):
        full = written = ""
    return _CppAlias(
        name,
        written if scope is None and written.isidentifier() else None,
        scope,
        full if _ALIAS_TARGET.fullmatch(full) else None,
        node.start_point.row + 1,
        _cpp_nested(node),
    )


# One level of indirection an alias may add over its class.
_ABSTRACT_INDIRECTION = ("abstract_pointer_declarator", "abstract_reference_declarator")
_INDIRECTION = ("pointer_declarator", "reference_declarator")


def _cpp_alias_parts(node: Node) -> tuple[Node | None, Node | None, bool]:
    """``(name, class type, expandable)`` of an alias, read past ``const`` and one ``*`` or ``&``.

    ``using Arg = const Vec3&;`` and ``typedef const Foo* FooPtr;`` name ``Vec3``
    and ``Foo``. A deeper ``using`` declarator (``**``, an array) still binds
    the name, but expands to nothing.
    """
    target = node.child_by_field_name("type")
    if node.type == "alias_declaration":
        if target is None or target.type != "type_descriptor":
            return node.child_by_field_name("name"), target, True
        declarator = target.child_by_field_name("declarator")
        inner = target.child_by_field_name("type")
        expandable = inner is not None and _one_indirection(declarator, _ABSTRACT_INDIRECTION)
        return node.child_by_field_name("name"), inner or target, expandable
    # A deeper ``typedef`` declarator (``**``, a function pointer) names no class.
    key = node.child_by_field_name("declarator")
    if key is not None and _one_indirection(key, _INDIRECTION) and key.named_children:
        key = key.named_children[-1]
    return key, target, True


def _one_indirection(declarator: Node | None, kinds: tuple[str, ...]) -> bool:
    """Is *declarator* absent, a bare name, or one ``*``/``&`` over a bare name?"""
    if declarator is None or declarator.type == "type_identifier":
        return True
    return declarator.type in kinds and not any(
        "declarator" in c.type for c in declarator.named_children
    )


def _names_template_parameter(node: Node, written: str) -> bool:
    """Does *written* name a parameter of a template around the alias?

    ``template <class T> using P = const T*;``, or a ``typedef`` in a function
    template's body. Any word of a parameter list counts, so a constrained or
    commented parameter is caught too.
    """
    if not written:
        return False
    head = re.compile(rf"\b{re.escape(scoped_type_segments(written)[0])}\b")
    parent = node.parent
    while parent is not None:
        if parent.type == "template_declaration":
            parameters = parent.child_by_field_name("parameters")
            if parameters is not None and head.search(parameters.text.decode("utf-8")):
                return True
        parent = parent.parent
    return False


def _cpp_alias_scope(node: Node) -> tuple[int, int] | None:
    """Preprocessor guards wrap file scope; namespaces and function bodies do not.

    One ``#if`` that splits a class head turns the whole include guard into an
    ``ERROR`` node (fmt/format.h), so recovery nodes are looked through too.
    """
    parent = node.parent
    while parent is not None and (parent.type.startswith("preproc_") or parent.type == "ERROR"):
        parent = parent.parent
    if parent is None or parent.type == "translation_unit":
        return None
    return node.start_byte, parent.end_byte


def _cpp_nested(node: Node) -> bool:
    """Is *node* inside a class or function body rather than at file or namespace level?"""
    parent = node.parent
    while parent is not None and parent.type != "translation_unit":
        if not (
            parent.type.startswith("preproc_")
            or parent.type
            in ("ERROR", "declaration_list", "namespace_definition", "linkage_specification")
        ):
            return True
        parent = parent.parent
    return False


def _cpp_declarations(node: Node) -> list[_CppBinding]:
    """Named variables/parameters, excluding function declarators and initializer uses."""
    found = []
    for declarator in node.children_by_field_name("declarator"):
        name = _cpp_declarator_name(declarator)
        if name is not None:
            found.append(_CppBinding(
                name.text.decode("utf-8"), name.start_byte, name.start_point.row + 1,
                node.type == "field_declaration",
            ))
    return found


def _cpp_declarator_name(node: Node | None) -> Node | None:
    """Unwrap a variable declarator without walking into a function or its value."""
    while node is not None:
        if node.type in ("identifier", "field_identifier"):
            return node
        if node.type not in (
            "init_declarator", "pointer_declarator", "reference_declarator",
            "parenthesized_declarator", "array_declarator",
        ):
            return None
        node = node.child_by_field_name("declarator") or next(iter(node.named_children), None)
    return None


def _is_pure(lines: list[str], symbol: Symbol) -> bool:
    """Whether *symbol*'s declaration lines end in ``= 0;``."""
    span = lines[max(symbol.start_line - 1, 0) : symbol.end_line]
    return bool(_PURE_VIRTUAL.search(" ".join(span)))
