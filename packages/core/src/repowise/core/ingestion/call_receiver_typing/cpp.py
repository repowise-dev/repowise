"""The callee a call typed as a C or C++ function lands on."""

from __future__ import annotations

import re

from ..models import Symbol
from ..type_names import scoped_type_segments

# ``virtual void f() = 0;``, a trailing ``const``/``override`` included.
_PURE_VIRTUAL = re.compile(r"=\s*0\s*;")


class CppFieldOwners:
    """The namespace a C or C++ name is seen from, and the callee a typed call lands on."""

    def _cpp_sees_namespace_of(self, sym_id: str, reader: tuple[str, int]) -> bool:
        """Does unqualified lookup at *reader* (file, line) climb to the namespace of *sym_id*?"""
        symbol = self._symbols_by_id[sym_id]
        chain = self._cpp_namespaces_at(self._symbol_paths_by_id[sym_id], symbol.start_line)
        return self._cpp_namespaces_at(*reader)[: len(chain)] == chain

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


def _is_pure(lines: list[str], symbol: Symbol) -> bool:
    """Whether *symbol*'s declaration lines end in ``= 0;``."""
    span = lines[max(symbol.start_line - 1, 0) : symbol.end_line]
    return bool(_PURE_VIRTUAL.search(" ".join(span)))
