"""The type an import gives a parent's name, where that is not a type of that name.

``use App\\Contracts\\Mailer as Port; class SmtpMailer implements Port``: looking ``Port``
up finds an unrelated type really called that. The import says which type is meant, so a
parent it renames is that type or nothing: no other tier may answer for it. A PHP ``use``
always says the namespace too, so it settles the parent renamed or not.

Ceilings: no edge through a barrel or a package that only forwards the type, to a type its
file exports under another name as well, to one two files declare (a C# partial class), or
to a C# alias of a nested type or of a name without its namespace. Not read here, so left
to the other tiers: a default import of a file that declares no default type, a C# alias
that another file's ``global using`` makes, a plain ``use`` in a PHP file of several
namespaces, and a name ``#[derive]`` lists, which is a macro. A PHP file that opens one
namespace twice is read as one block, so a ``use`` of the first holds in the second. A TypeScript ``const`` of the alias' name in
a namespace or function around the class, and a JavaScript class assigned another value, are
not seen.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .lang_helpers.python import is_local_definition
from .models import TS_JS_LANGUAGES, HeritageRelation, Import, NamedBinding, ParsedFile, Symbol
from .symbol_identity import file_of_symbol
from .type_engine.facts import unpack_header

#: What names no type: a star, a module.
_NO_NAME = frozenset({None, "", "*"})

#: The kinds a parent can have, by language and relation, then by language, then for the rest.
_FITTING: dict[tuple[str, str], frozenset[str]] = {
    ("php", "extends"): frozenset({"class", "interface"}),
    ("php", "implements"): frozenset({"interface"}),
    ("php", "mixin"): frozenset({"trait"}),
    ("rust", ""): frozenset({"trait"}),
    ("", ""): frozenset({"class", "interface", "trait", "type_alias"}),
}
#: The languages that import only what stands at the top of a module.
_TOP_LEVEL_IMPORTS = frozenset({"python"}) | TS_JS_LANGUAGES
_JVM_IMPORTERS = frozenset({"kotlin", "scala"})


def _fitting_kinds(language: str, relation: str) -> frozenset[str]:
    return (
        _FITTING.get((language, relation)) or _FITTING.get((language, "")) or _FITTING["", ""]
    )


#: A type's id, its kind, and the type or module around it.
_Type = tuple[str, str, str | None]


def importable_types(parsed: ParsedFile) -> dict[str, tuple[_Type, ...]]:
    """What the names an import takes from *parsed*'s file mean.

    An update compares this to tell whom an edit reaches, so a new condition belongs here.
    """
    elsewhere = _names_of_others(parsed)
    default = parsed.export_aliases.get("default")
    found: dict[str, list[_Type]] = defaultdict(list)
    for sym in parsed.symbols:
        if sym.kind in _FITTING["", ""] and sym.name not in elsewhere and _is_exported(sym, parsed):
            names = {sym.name}
            if sym.name == default:
                # Beside ``export *`` the type's own name may mean another file's.
                names = {"default"} if _passes_on(parsed) else {sym.name, "default"}
            for name in names:
                found[name].append((sym.id, sym.kind, sym.parent_name))
    return {name: tuple(types) for name, types in found.items()}


def _names_of_others(parsed: ParsedFile) -> set[str]:
    """The names that, imported from *parsed*'s file, may not mean the type it declares."""
    names = {b.local_name for imp in parsed.imports for b in imp.bindings}
    for exported, local in parsed.export_aliases.items():
        if exported not in ("default", local):
            names |= {exported, local}
    if parsed.file_info.language == "python" and parsed.flow is not None:
        # The last statement to bind a name decides. A second class of it is ``Real#1`` there.
        for member in unpack_header(parsed.flow).members:
            means = {
                one[1].partition("#")[0] if one and one[0] == "class" else None
                for one in _may_be(member.value)
            }
            if means != {member.name}:
                names.add(member.name)
    return names


def _is_exported(sym: Symbol, parsed: ParsedFile) -> bool:
    language = parsed.file_info.language
    if language in _TOP_LEVEL_IMPORTS and sym.parent_name:
        return False
    if language in TS_JS_LANGUAGES and sym.visibility == "private":
        return not _passes_on(parsed)
    return not is_local_definition(sym)


def _passes_on(parsed: ParsedFile) -> bool:
    """Whether *parsed*'s file has an ``export *``, which may give a name another file's type."""
    return any(b.local_name == "*" for imp in parsed.imports for b in imp.bindings)


def _may_be(expression: Any, table: Any = (), seen: set[int] | None = None) -> set[Any]:
    """What a type engine expression may be: classes, imports, and as it stands what is neither.

    Without None, the stand-in for an import that failed.
    """
    seen = set() if seen is None else seen  # each definition of a table once
    head, *rest = expression or ("unread",)
    if head == "slice":  # with a table of its own, which ``use`` points into
        return _may_be(rest[1], rest[0])
    if head == "use":
        new = set(rest[0]) - seen
        seen |= new
        return {one for at in new for one in _may_be(table[at], table, seen)}
    if head in ("any", "choice", "loop"):
        parts = rest[0] if head == "any" else rest
        return {one for part in parts for one in _may_be(part, table, seen)}
    if head in ("decorated", "item"):  # ``Port[Order]`` is a ``Port``
        return _may_be(rest[0], table, seen)
    return set() if head == "none" else {expression}


def _python_bases(parsed: ParsedFile) -> dict[str, list[set[tuple[Any, ...]]]]:
    if parsed.file_info.language != "python" or parsed.flow is None:
        return {}
    types = unpack_header(parsed.flow).types
    return {decl.symbol_id: [_may_be(base) for base in decl.bases] for decl in types if decl.symbol_id}


def _arity(arguments: str) -> int:
    """How many type arguments ``int, Map<A, B>>`` holds, the text behind the first ``<``."""
    depth, count = 0, 1
    for char in arguments:
        depth += (char in "<([") - (char in ">)]")
        count += char == "," and depth == 0
    return count


def _php_renames(binding: NamedBinding) -> bool:
    return (binding.exported_name or "").rpartition("\\")[2].lower() != binding.local_name.lower()


@dataclass(frozen=True)
class _ImportingFile:
    """What the imports of one file bind, and where."""

    path: str
    language: str
    #: The imports that bind a name, by that name.
    bindings: dict[str, list[tuple[Import, NamedBinding]]]
    #: The lines of each declaration that may hold an import.
    spans: list[tuple[int, int]]
    #: What the bases of each Python class mean where it stands, by the class's id.
    bases: dict[str, list[set[tuple[Any, ...]]]]
    #: The spans around each import asked about, by its line.
    around: dict[int, list[tuple[int, int]]] = field(default_factory=dict)

    @classmethod
    def of(cls, path: str, parsed: ParsedFile) -> _ImportingFile:
        language = parsed.file_info.language
        names: dict[str, list[tuple[Import, NamedBinding]]] = defaultdict(list)
        for imp in parsed.imports:
            if language in TS_JS_LANGUAGES and imp.raw_statement.lstrip().startswith("export"):
                continue  # ``export { A as B } from``: B is no name of this file
            for binding in imp.bindings:
                local = binding.local_name
                names[local.lower() if language == "php" else local].append((imp, binding))
        spans = [(s.start_line, s.end_line) for s in parsed.symbols if s.start_line < s.end_line]
        return cls(path, language, names, spans, _python_bases(parsed))

    def bound(self, rel: HeritageRelation) -> list[tuple[Import, NamedBinding]]:
        """The imports that bind *rel*'s parent name where it is written."""
        key = rel.parent_name.lower() if self.language == "php" else rel.parent_name
        held = [found for found in self.bindings.get(key, ()) if self._reaches(found[0], rel.line)]
        return [found for found in held if found[0].scopes is not None] or held

    def _reaches(self, imp: Import, line: int) -> bool:
        """Whether *imp* binds its names at *line*: one in a module, a namespace, an object
        or a function binds them there only."""
        if imp.scopes is not None:
            return any(start <= line <= end for start, end in imp.scopes)
        at = imp.line
        if at is None:
            return True
        if at not in self.around:  # what starts on the import's own line stands beside it
            self.around[at] = [(start, end) for start, end in self.spans if start < at <= end]
        return all(start <= line <= end for start, end in self.around[at])


class ImportedParents:
    """Parents read through the import that binds their name."""

    def __init__(
        self,
        parsed_files: Mapping[str, ParsedFile],
        types_by_name: Mapping[str, list[str]],
        jvm_index: Any | None = None,
    ) -> None:
        self._parsed_files = parsed_files
        #: Every shared type's id, by its bare name.
        self._types_by_name = types_by_name
        self._jvm_index = jvm_index
        #: The file last asked about: parents come file by file.
        self._file = _ImportingFile("", "", {}, [], {})
        #: :func:`importable_types` by file, and every type's id by its name in lower case.
        self._importable: dict[str, dict[str, tuple[_Type, ...]]] = {}
        self._folded: dict[str, list[str]] | None = None
        #: The id and kind of each file's symbols.
        self._kinds: dict[str, set[tuple[str, str]]] = {}
        #: The ids of each file's top-level types, by their namespace.
        self._namespaces: dict[str, dict[str, set[str]]] = {}

    def parent(
        self, file_path: str, rel: HeritageRelation, child_id: str
    ) -> tuple[bool, str | None]:
        """What the imports of *file_path* make *rel*'s parent, as ``(settled, id)``."""
        if rel.written not in ("", rel.parent_name) or rel.kind == "derive":
            return False, None  # a member of something else, or a macro
        if self._file.path != file_path:
            self._file = _ImportingFile.of(file_path, self._parsed_files[file_path])
        language = self._file.language
        bound = self._file.bound(rel)
        if language in ("php", "csharp"):
            return self._by_full_name(file_path, rel, child_id, bound)
        if not bound or not all(self._renames(imp, binding) for imp, binding in bound):
            return False, None
        bases = self._file.bases.get(child_id)
        if bases is not None and not self._is_import(bases, bound):
            return False, None  # another statement gave the name its value at that line
        found = {self._in_its_file(imp, b, rel, language) for imp, b in bound}
        return True, found.pop() if len(found) == 1 else None

    def _by_full_name(
        self,
        file_path: str,
        rel: HeritageRelation,
        child_id: str,
        bound: list[tuple[Import, NamedBinding]],
    ) -> tuple[bool, str | None]:
        """:meth:`parent` where an import gives a full name and no file."""
        if self._file.language == "php":
            if len(self._top_level(file_path, "php")) > 1:  # whose ``use`` it is, is not told
                return any(_php_renames(b) for _, b in bound), None
            return bool(bound), self._named(bound, rel, "php", "\\")
        aliases = [(imp, b) for imp, b in bound if b.is_module_alias]
        if not aliases or self._declared_around(file_path, child_id, rel.parent_name):
            return False, None
        return True, self._named(aliases, rel, "csharp", ".")

    @staticmethod
    def _is_import(
        bases: list[set[tuple[Any, ...]]], bound: list[tuple[Import, NamedBinding]]
    ) -> bool:
        """Whether one of a Python class's *bases* is one of *bound* and nothing else."""
        imported = {
            ("import", module, b.exported_name)
            for imp, b in bound
            # ``from . import Real`` has the path ``.Real`` here.
            for module in (imp.module_path, imp.module_path.removesuffix(b.exported_name or ""))
        }
        return any(base and base <= imported for base in bases)

    def _declared_around(self, file_path: str, child_id: str, name: str) -> bool:
        """Whether a C# namespace *file_path* writes into holds the type *name*, which an alias
        above the namespace does not hide. So may a parent of the class around the child."""
        ids = self._types_by_name.get(name, ())
        if child_id.count("::") > 1 and any(type_id.count("::") > 1 for type_id in ids):
            return True
        around = [f"{space}." for space in self._top_level(file_path, "csharp")]
        return any(
            space and type_id in held and any(own.startswith(f"{space}.") for own in around)
            for type_id in ids
            for space, held in self._top_level(file_of_symbol(type_id), "csharp").items()
        )

    def _renames(self, imp: Import, binding: NamedBinding) -> bool:
        if binding.exported_name == "default":
            return "default" in self._importable_from(binding.source_file or imp.resolved_file)
        return (
            not binding.is_module_alias
            and binding.exported_name not in _NO_NAME
            and binding.exported_name != binding.local_name
        )

    def _importable_from(self, source: str | None) -> dict[str, tuple[_Type, ...]]:
        parsed = self._parsed_files.get(source or "")
        if source is None or parsed is None:
            return {}
        if source not in self._importable:
            self._importable[source] = importable_types(parsed)
        return self._importable[source]

    def _in_its_file(
        self, imp: Import, binding: NamedBinding, rel: HeritageRelation, language: str
    ) -> str | None:
        """The type *binding* renames, in the file its import resolved to."""
        source, name = binding.source_file or imp.resolved_file or "", binding.exported_name
        if language in _JVM_IMPORTERS and (
            # The resolver may have matched the file by its name alone.
            self._jvm_index is None
            or self._jvm_index.files_for_fqn(imp.module_path) != (source,)
        ):
            return None
        path = (None, "", *re.split(r"\W+", imp.module_path))
        found = [t for t in self._importable_from(source).get(name or "", ()) if t[2] in path]
        kinds = _fitting_kinds(language, rel.kind)
        fits = any(kind in kinds for _, kind, _ in found)
        return found[0][0] if fits and len({type_id for type_id, *_ in found}) == 1 else None

    def _named(
        self,
        bound: list[tuple[Import, NamedBinding]],
        rel: HeritageRelation,
        language: str,
        separator: str,
    ) -> str | None:
        """The one type of the repository with the full name *bound* gives the parent."""
        names = {binding.exported_name or "" for _, binding in bound}
        written, _, arguments = names.pop().partition("<") if len(names) == 1 else ("", "", "")
        if not written or ">." in arguments:
            return None  # two names, or a member of a generic type
        namespace, _, name = written.rpartition(separator)
        if arguments:
            namespace += f"<{_arity(arguments)}"
        if language == "php":
            return self._php_type(namespace, name, rel, {b.source_file for _, b in bound})
        kinds = _fitting_kinds(language, rel.kind)
        held = [
            (space, type_id)
            for type_id in self._types_by_name.get(name, ())
            if self.is_kind(type_id, kinds)
            for space, ids in self._top_level(file_of_symbol(type_id), language).items()
            if type_id in ids and f".{space}".endswith(f".{namespace}")
        ]
        # Two: inside a namespace the alias may mean the one further in.
        return held[0][1] if len(held) == 1 and held[0][0] == namespace else None

    def _php_type(
        self, namespace: str, name: str, rel: HeritageRelation, sources: set[str | None]
    ) -> str | None:
        """PHP compares names in any case, and its facts hold namespaces in lower case."""
        kinds = _fitting_kinds("php", rel.kind)
        found = {
            type_id
            for type_id in self._named_in_any_case(name.lower())
            if type_id in self._top_level(file_of_symbol(type_id), "php").get(namespace.lower(), ())
            and self.is_kind(type_id, kinds)
        }
        if len(found) > 1:
            # A fixture may declare the class again; the autoload map says which file is meant.
            found = {type_id for type_id in found if file_of_symbol(type_id) in sources}
        return found.pop() if len(found) == 1 else None

    def _named_in_any_case(self, name: str) -> list[str]:
        if self._folded is None:
            self._folded = defaultdict(list)
            for written, ids in self._types_by_name.items():
                self._folded[written.lower()] += ids
        return self._folded.get(name, [])

    def is_kind(self, type_id: str, kinds: frozenset[str]) -> bool:
        path = file_of_symbol(type_id)
        if path not in self._kinds:
            parsed = self._parsed_files.get(path)
            self._kinds[path] = {(s.id, s.kind) for s in parsed.symbols} if parsed else set()
        return any((type_id, kind) in self._kinds[path] for kind in kinds)

    def _top_level(self, path: str, language: str) -> dict[str, set[str]]:
        """The ids of the types *path* declares in no other type, by their namespace, which
        ends in ``<`` and the number of type parameters for a generic one."""
        parsed = self._parsed_files.get(path)
        if parsed is None or parsed.file_info.language != language or parsed.flow is None:
            return {}
        held = self._namespaces.get(path)
        if held is None:
            held = self._namespaces[path] = {}
            for decl in unpack_header(parsed.flow).types:
                # A generic C# type is another type than the plain one of its name.
                arity = len(decl.tparams) if language == "csharp" else 0
                generic = f"<{arity}" if arity else ""
                if decl.symbol_id and decl.outer is None:
                    held.setdefault(decl.space + generic, set()).add(decl.symbol_id)
        return held
