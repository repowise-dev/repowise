"""What Kotlin sees of a Java file: its types, and what their methods take and give.

Java stores no facts, so a method's types are read from the text of its signature. A name
that could be a type parameter, or a type Kotlin sees as another one, stays unread.
"""

from __future__ import annotations

import re
from collections.abc import Collection

from ....models import ParsedFile
from ....return_types import declared_return_type, signature_parameters
from ...facts import REST, Header, Member, Param, TRef
from ...neighbours import neighbour_header

_PRIMITIVES = {
    name: name.capitalize()
    for name in ("boolean", "byte", "char", "short", "int", "long", "float", "double")
}
#: What Kotlin calls the types every Java file names without an import.
_ALWAYS = {
    **_PRIMITIVES,
    **{name: name for name in ("Boolean", "Byte", "Short", "Long", "Float", "Double", "String")},
    **{"Integer": "Int", "Character": "Char", "Object": "Any", "void": "Unit"},
}
#: Kotlin has its own types for many of these (``java.util.List``).
_SEEN_AS_OTHERS = ("java.lang.", "java.util.", "kotlin.")
_NOT_TYPE = re.compile(r"@[\w.]+(?:\s*\([^()]*\))?|\bfinal\b")
_STATIC = re.compile(r"import\s+static\b")
_ARGUMENTS = re.compile(r"<[^<>]*>")
_NAME = re.compile(r"[^\W\d][\w$]*(?:\.[^\W\d][\w$]*)*")


def java_header(parsed: ParsedFile, space: str, declared: Collection[str]) -> Header:
    """What the Java file *parsed* of the package *space* declares. *declared*: the names
    of the repo's types."""
    derived = frozenset(relation.child_name for relation in parsed.heritage)
    header = neighbour_header(
        parsed.symbols, derived, lambda _: False, lambda _: False, marks_static=True
    )
    lines = [
        line.module_path for line in parsed.imports if not _STATIC.match(line.raw_statement)
    ]
    imported = {full.rpartition(".")[2]: full for full in lines if not full.endswith(".*")}
    written = {
        symbol.id: symbol.signature or ""
        for symbol in parsed.symbols
        if symbol.kind in ("method", "function")
    }

    def typed(text: str) -> TRef:
        return _type(text, imported, declared)

    def read(member: Member) -> Member:
        signature = written.get(member.symbol_id or "")
        params = signature_parameters(signature) if signature else None
        if signature is None or params is None:
            return member
        return member._replace(
            params=tuple(parameter(i, one) for i, one in enumerate(params)),
            ret=typed(declared_return_type(signature) or ""),
        )

    def parameter(number: int, text: str) -> Param:
        rest = "..." in text
        # ``int[] a`` can be written ``int a[]``.
        before, _, name = _NOT_TYPE.sub(" ", text).replace("...", " ").strip().rpartition(" ")
        arrays = "[]" * name.count("[]")
        return Param(f"p{number}", typed(before + arrays), REST if rest else None)

    return Header(
        types=tuple(
            t._replace(space=space, members=tuple(map(read, t.members))) for t in header.types
        ),
        members=tuple(
            Member(full.rpartition(".")[2], "import", value=("import", full.removesuffix(".*")))
            for full in lines
        ),
    )


def _type(text: str, imported: dict[str, str], declared: Collection[str]) -> TRef:
    text = _NOT_TYPE.sub(" ", text).strip()
    while (shorter := _ARGUMENTS.sub("", text)) != text:
        text = shorter
    text = "".join(text.split())
    if text.endswith("[]"):
        inside = text[:-2]
        if inside in _PRIMITIVES:
            return ("n", f"kotlin.{_PRIMITIVES[inside]}Array", (), None)
        return ("n", "kotlin.Array", (_type(inside, imported, declared),), None)
    if not _NAME.fullmatch(text):
        return None
    first, *others = text.split(".")
    if first in imported:
        if imported[first].startswith(_SEEN_AS_OTHERS):
            return None
    elif text in _ALWAYS:
        return ("n", f"kotlin.{_ALWAYS[text]}", (), None)
    elif (
        text.startswith(_SEEN_AS_OTHERS)
        or len(first) == 1
        or not (first in declared or (others and first.islower()))
    ):
        return None
    ref: TRef = None
    for part in (first, *others):
        ref = ("n", part, (), ref)
    return ref
