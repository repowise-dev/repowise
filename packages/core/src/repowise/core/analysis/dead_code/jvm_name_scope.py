"""Whether a JVM file's bare type name can refer to a given class.

Java, Kotlin and Scala use a type from their own package by its bare name, so
a class's name written in another file is usually a use the import graph
cannot see. It is not one when the name means a different type there: a
nested record of the same name, or a generated protobuf message imported from
another package. Reading those as uses hides a class nothing references.

A bare name in file W can refer to class ``C`` of package ``P`` when W does not
declare or explicitly import another ``C`` (either shadows it), and one of:

* W is in package ``P``;
* W writes ``P.C`` (a single-type import, a static import, a qualified use)
  or imports ``P.*``;
* no other file declares or imports a type named ``C``, so the name has
  nothing else to mean. A Kotlin ``expect``/``actual`` pair is one type.

A qualified ``O.C``, where ``O`` is a type C's own file declares and W can see
``O`` by the same rules, refers to ``C`` whatever else is named ``C``: that is
how a nested type is written from outside its parent.

Text-level, like the rest of the name scan. A declaration keyword followed by
the name in a comment reads as a second declaration, which only keeps a
finding reported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ...ingestion.lang_helpers.jvm_header import PACKAGE_RE
from ...ingestion.languages.jvm_same_package import _IMPORT_LINE_RE

#: Keywords that declare a type. ``message`` is a protobuf declaration, whose
#: generated class shares the message's name.
_TYPE_KEYWORDS = r"(?:class|interface|enum|record|object|trait|typealias|message)"

#: A Kotlin ``expect`` or ``actual`` declaration is the same multiplatform type
#: in another source set, not another type.
_MULTIPLATFORM_RE = re.compile(r"\b(?:expect|actual)\b")

#: Every type name a file declares, nested or not. ``enum class X`` is Kotlin's
#: enum: the optional ``class`` keeps the capture on ``X``.
_DECLARED_TYPE_RE = re.compile(rf"\b{_TYPE_KEYWORDS}\s+(?:class\s+)?(\w+)")

#: The word after each type keyword. The word is only looked at, so in ``enum
#: class X`` both keywords are read: ``class`` is followed by ``X``.
_KEYWORD_TARGET_RE = re.compile(rf"\b{_TYPE_KEYWORDS}(?=\s+(\w+))")

#: What each import line names, with the ``*`` of a wildcard.
_IMPORTED_PATH_RE = re.compile(r"^[^\S\n]*import(?=\s+([\w.]+\*?))", re.MULTILINE)


@dataclass(frozen=True, slots=True)
class _FileNames:
    """What one file's text says about type names, whichever name is asked about."""

    package: str
    declared: frozenset[str]
    """Types it declares, without the halves of a multiplatform type."""
    imported: dict[str, str]
    """The imported full name by its last segment; empty when two share one."""
    wildcards: tuple[str, ...]
    """Imported paths that may take in a whole package: ``a.b.*``, Scala's ``a.b._``."""


class JvmNameScope:
    """Answers :meth:`can_refer` over one source map.

    A common name has a writer in most files of a repository, so what a file
    says is read once and looked up per name. Texts are not kept: a dotted name
    is searched in the source bytes, and only a file that holds it is decoded
    again.
    A name is an ASCII identifier, the only kind the occurrence scan finds.
    """

    def __init__(self, source_map: dict[str, bytes]) -> None:
        self._source_map = source_map
        self._names: dict[str, _FileNames] = {}
        self._declared_elsewhere: dict[tuple[str, str], bool] = {}
        self._types: dict[str, frozenset[str]] = {}

    def can_refer(self, name: str, declaring: str, writers: set[str], writer: str) -> bool:
        """Whether *name* written in *writer* can mean the class *declaring* declares.

        *writers* is every file writing *name*, used to tell whether the name
        is declared anywhere else.
        """
        package = self._file(declaring).package
        if self._qualified_by_own_type(name, declaring, writer, package):
            return True
        fqn = f"{package}.{name}" if package else name
        if self._means_other(writer, name, fqn):
            return False
        if self._sees(writer, fqn, package):
            return True
        key = (name, declaring)
        elsewhere = self._declared_elsewhere.get(key)
        if elsewhere is None:
            elsewhere = any(
                self._means_other(path, name, fqn) for path in writers if path != declaring
            )
            self._declared_elsewhere[key] = elsewhere
        return not elsewhere

    def _qualified_by_own_type(self, name: str, declaring: str, writer: str, package: str) -> bool:
        """Whether *writer* writes ``O.name`` for a type ``O`` of *declaring* it can see.

        A nested type (a sealed class's ``data object``, an enum's holder) is
        written through its parent, ``InitStatus.Pending``, so its bare name
        repeats across unrelated parents. The parent's name settles which one.
        """
        if f".{name}".encode() not in self._source_map.get(writer, b""):
            return False
        for outer in self._declared_types(declaring):
            if outer == name or not self._writes(writer, f"{outer}.{name}", r"(?<!\w)"):
                continue
            outer_fqn = f"{package}.{outer}" if package else outer
            if self._means_other(writer, outer, outer_fqn):
                continue
            if self._sees(writer, outer_fqn, package):
                return True
        return False

    def _declared_types(self, path: str) -> frozenset[str]:
        types = self._types.get(path)
        if types is None:
            types = self._types[path] = frozenset(_DECLARED_TYPE_RE.findall(self._text(path)))
        return types

    def _means_other(self, path: str, name: str, fqn: str) -> bool:
        """Whether *path* declares its own *name* or imports one other than *fqn*."""
        file = self._file(path)
        return name in file.declared or file.imported.get(name, fqn) != fqn

    def _sees(self, path: str, fqn: str, package: str) -> bool:
        """Whether *path* is in *package*, imports every type of it, or writes *fqn*."""
        file = self._file(path)
        if file.package == package:
            return True
        if not package:
            return False  # a class in the default package cannot be imported
        whole = (f"{package}.*", f"{package}._")
        return any(named.startswith(whole) for named in file.wildcards) or self._writes(
            path, fqn, r"(?<![\w.])"
        )

    def _writes(self, path: str, dotted: str, before: str) -> bool:
        """Whether *path* writes *dotted* as a whole, after what *before* allows."""
        if dotted.encode() not in self._source_map.get(path, b""):
            return False
        return re.search(rf"{before}{re.escape(dotted)}\b", self._text(path)) is not None

    def _file(self, path: str) -> _FileNames:
        names = self._names.get(path)
        if names is None:
            names = self._names[path] = _read_names(self._text(path))
        return names

    def _text(self, path: str) -> str:
        return self._source_map.get(path, b"").decode("utf-8", "replace")


def _read_names(text: str) -> _FileNames:
    package = PACKAGE_RE.search(text)
    imported: dict[str, str] = {}
    for path in _IMPORT_LINE_RE.findall(text):
        last = path.rsplit(".", 1)[-1]
        if imported.setdefault(last, path) != path:
            imported[last] = ""
    return _FileNames(
        package=package.group(1) if package else "",
        declared=_declared_names(text),
        imported=imported,
        wildcards=tuple(
            path for path in _IMPORTED_PATH_RE.findall(text) if ".*" in path or "._" in path
        ),
    )


def _declared_names(text: str) -> frozenset[str]:
    """The types *text* declares that are not a multiplatform half."""
    names: set[str] = set()
    ends: dict[str, int] = {}
    for match in _KEYWORD_TARGET_RE.finditer(text):
        name = match.group(1)
        # ``record record record`` declares one type of that name, not two.
        if name in names or match.start() < ends.get(name, 0):
            continue
        ends[name] = match.end(1)
        start = text.rfind("\n", 0, match.start()) + 1
        end = text.find("\n", match.end(1))
        if not _MULTIPLATFORM_RE.search(text, start, end if end >= 0 else len(text)):
            names.add(name)
    return frozenset(names)
