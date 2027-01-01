"""The type an import gives a parent's name, where that is not a type of that name.

``use App\\Contracts\\Mailer as Port; class SmtpMailer implements Port``: looking ``Port``
up finds an unrelated type really called that. The import says which type is meant, so a
parent it renames is that type or nothing: no other tier may answer for it. A PHP ``use``
always says the namespace too, so it settles the parent renamed or not.

Ceilings: no edge through a barrel or a package that only forwards the type, to a type two
files declare (a C# partial class), or to a C# alias of a nested or generic type or of a
name without its namespace. Not read here, so left to the other tiers: a default import, a
C# alias that another file's ``global using`` makes, a ``use`` in a PHP file of several
namespaces, and a name ``#[derive]`` lists, which is a macro.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .models import TS_JS_LANGUAGES, HeritageRelation, Import, NamedBinding, ParsedFile
from .symbol_identity import file_of_symbol
from .type_engine.facts import unpack_header

#: What a name says nothing about: a default export, a star, a module.
_NO_NAME = frozenset({None, "", "default", "*"})

#: The kinds a parent can have, by language and relation, then by language, then for the rest.
_FITTING: dict[tuple[str, str], frozenset[str]] = {
    ("php", "extends"): frozenset({"class", "interface"}),
    ("php", "implements"): frozenset({"interface"}),
    ("php", "mixin"): frozenset({"trait"}),
    ("rust", ""): frozenset({"trait"}),
    ("", ""): frozenset({"class", "interface", "trait", "type_alias"}),
}
#: What a file may make of an imported name by assigning to it.
_VALUES = frozenset({"constant", "variable", "function"})
_JVM_IMPORTERS = frozenset({"kotlin", "scala"})


def _fitting_kinds(language: str, relation: str) -> frozenset[str]:
    return (
        _FITTING.get((language, relation)) or _FITTING.get((language, "")) or _FITTING["", ""]
    )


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
        #: The file last asked about, and what its imports bind.
        self._bound_names: tuple[str, dict[str, list[tuple[Import, NamedBinding]]]] = ("", {})
        #: The ids of each file's top-level types, by their namespace.
        self._namespaces: dict[str, dict[str, set[str]]] = {}

    def parent(self, file_path: str, rel: HeritageRelation) -> tuple[bool, str | None]:
        """What the imports of *file_path* make *rel*'s parent, as ``(settled, id)``."""
        if rel.written not in ("", rel.parent_name) or rel.kind == "derive":
            return False, None  # a member of something else, or a macro
        language = self._parsed_files[file_path].file_info.language
        bound = self._bound(file_path, rel, language)
        if language == "php":
            if len(self._top_level(file_path, language)) > 1:
                return False, None
            return bool(bound), self._named(bound, rel, language, "\\")
        if language == "csharp":
            aliases = [(imp, b) for imp, b in bound if b.is_module_alias]
            return bool(aliases), self._named(aliases, rel, language, ".")
        if not bound or not all(self._renames(binding) for _, binding in bound):
            return False, None
        found = {self._in_its_file(imp, b, rel, language) for imp, b in bound}
        return True, found.pop() if len(found) == 1 else None

    def _bound(
        self, file_path: str, rel: HeritageRelation, language: str
    ) -> list[tuple[Import, NamedBinding]]:
        """The imports that bind *rel*'s parent name where it is written."""
        key = rel.parent_name.lower() if language == "php" else rel.parent_name
        held = [
            (imp, binding)
            for imp, binding in self._bindings(file_path, language).get(key, ())
            if self._reaches(file_path, imp, rel.line)
        ]
        symbols = self._parsed_files[file_path].symbols if held else ()
        if any(s.name == rel.parent_name and s.kind in _VALUES and not s.parent_name for s in symbols):
            return []  # the file gives the name another value
        return [found for found in held if found[0].scopes is not None] or held

    def _bindings(
        self, file_path: str, language: str
    ) -> dict[str, list[tuple[Import, NamedBinding]]]:
        """What *file_path* imports, by local name. Kept for one file: parents come file by file."""
        if self._bound_names[0] != file_path:
            names: dict[str, list[tuple[Import, NamedBinding]]] = {}
            for imp in self._parsed_files[file_path].imports:
                if language in TS_JS_LANGUAGES and imp.raw_statement.lstrip().startswith("export"):
                    continue  # ``export { A as B } from``: B is no name of this file
                for binding in imp.bindings:
                    local = binding.local_name
                    key = local.lower() if language == "php" else local
                    names.setdefault(key, []).append((imp, binding))
            self._bound_names = (file_path, names)
        return self._bound_names[1]

    def _reaches(self, file_path: str, imp: Import, line: int) -> bool:
        """Whether *imp* binds its names at *line*: one in a module, a namespace, an object
        or a function binds them there only."""
        if imp.scopes is not None:
            return any(start <= line <= end for start, end in imp.scopes)
        return imp.line is None or all(
            s.start_line <= line <= s.end_line
            for s in self._parsed_files[file_path].symbols
            if s.start_line <= imp.line <= s.end_line
        )

    @staticmethod
    def _renames(binding: NamedBinding) -> bool:
        return (
            not binding.is_module_alias
            and binding.exported_name not in _NO_NAME
            and binding.exported_name != binding.local_name
        )

    def _in_its_file(
        self, imp: Import, binding: NamedBinding, rel: HeritageRelation, language: str
    ) -> str | None:
        """The type *binding* renames, in the file its import resolved to."""
        source, name = binding.source_file or imp.resolved_file or "", binding.exported_name
        parsed = self._parsed_files.get(source)
        if parsed is None or name is None or parsed.export_aliases.get(name, name) != name:
            return None
        if language in _JVM_IMPORTERS and (
            # The resolver may have matched the file by its name alone.
            self._jvm_index is None
            or self._jvm_index.files_for_fqn(imp.module_path) != (source,)
        ):
            return None
        if any(name == b.local_name for i in parsed.imports for b in i.bindings):
            return None  # the file passes on another file's type of the name
        kinds = _fitting_kinds(language, rel.kind)
        ids = {i for i in self._types_by_name.get(name, ()) if file_of_symbol(i) == source}
        return ids.pop() if len(ids) == 1 and self.is_kind(min(ids), kinds) else None

    def _named(
        self,
        bound: list[tuple[Import, NamedBinding]],
        rel: HeritageRelation,
        language: str,
        separator: str,
    ) -> str | None:
        """The one type of the repository with the full name *bound* gives the parent."""
        names = {binding.exported_name or "" for _, binding in bound}
        if len(names) != 1:
            return None
        namespace, _, name = names.pop().rpartition(separator)
        if language == "php":  # its facts hold names in lower case, as PHP compares them
            namespace = namespace.lower()
        kinds = _fitting_kinds(language, rel.kind)
        found = {
            type_id
            for type_id in self._types_by_name.get(name, ())
            if type_id in self._top_level(file_of_symbol(type_id), language).get(namespace, ())
            and self.is_kind(type_id, kinds)
        }
        if language == "php" and len(found) > 1:
            # A fixture may declare the class again; the autoload map says which file is meant.
            sources = {binding.source_file for _, binding in bound}
            found = {type_id for type_id in found if file_of_symbol(type_id) in sources}
        return found.pop() if len(found) == 1 else None

    def is_kind(self, type_id: str, kinds: frozenset[str]) -> bool:
        symbols = self._parsed_files[file_of_symbol(type_id)].symbols
        return any(s.id == type_id and s.kind in kinds for s in symbols)

    def _top_level(self, path: str, language: str) -> dict[str, set[str]]:
        """The ids of the types *path* declares in no other type, by their namespace."""
        parsed = self._parsed_files[path]
        if parsed.file_info.language != language or parsed.flow is None:
            return {}
        held = self._namespaces.get(path)
        if held is None:
            held = self._namespaces[path] = {}
            for decl in unpack_header(parsed.flow).types:
                # A generic C# type is another type than the plain one of its name.
                generic = language == "csharp" and decl.tparams
                if decl.symbol_id and decl.outer is None and not generic:
                    held.setdefault(decl.space, set()).add(decl.symbol_id)
        return held
