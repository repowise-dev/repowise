"""What Swift sees of the other languages in its build: the functions of C, the classes of
Objective-C and what a Kotlin framework declares.

They enter the index by name: little is known of what they take, and what they give only
where a header of Objective-C writes it, so they answer a call only where no Swift
declaration does. Which file sees which header is for who builds the engine to say.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping
from pathlib import PurePosixPath

from ....models import Symbol
from ....parser.flow.swift import FILE, SELF
from ....symbol_identity import file_of_symbol
from ...facts import REST, Header, Member, Param, TRef, TypeDecl

#: What the paths of their modules start with. A module is one file to the index: one class
#: can be declared in one file and written in another.
FOREIGN = "?foreign"
_FUNCTIONS_ONLY = frozenset({"c", "cpp"})
C_LANGUAGES = _FUNCTIONS_ONLY | {"objectivec"}
FOREIGN_LANGUAGES = C_LANGUAGES | {"kotlin"}

_TYPES = frozenset({"class", "struct", "interface", "enum"})
_MEMBERS = {"method": "function", "function": "function", "property": "property", "variable": "property"}
_ANY = (Param("arguments", None, REST),)
_RESULT = re.compile(
    r"(?P<sign>[-+])\s*\((?P<method>[^()]*)\)"
    r"|@property\s*(?:\((?P<attributes>[^()]*)\))?\s*(?P<property>[^;=]*?)\s*\b\w+\s*;?\s*$"
)
_QUALIFIERS = re.compile(
    r"\b(?:nullable|nonnull|null_unspecified|_Nullable|_Nonnull|_Null_unspecified|__kindof|const"
    r"|__strong|__weak|__autoreleasing|IBOutlet)\b|<[^<>]*(?:<[^<>]*>[^<>]*)*>"
)
#: What stands behind a declaration for the compiler, and the name it may have for Swift.
_MACRO = re.compile(r"(?:\s*\b[A-Z][A-Z_]{3,}\b(?:\((?:[^()]|\([^()]*\))*\))?)+(?=\s*;?\s*$)")
_SWIFT_NAME = re.compile(r"\bNS_SWIFT_NAME\((\w+)\b(?!\.)")
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z0-9_]+|[^A-Za-z]")
_PREPOSITIONS = frozenset(
    {"about", "after", "at", "before", "by", "for", "from", "in", "into", "of", "on", "onto"}
    | {"over", "to", "toward", "under", "using", "via", "with"}
)
_POINTER = re.compile(r"(\w+)\s*\*")
_BRIDGED = {"BOOL": "Bool", "bool": "Bool", "NSInteger": "Int", "NSString *": "String", "NSString*": "String"}


def foreign_header(
    declared: Iterable[tuple[Symbol, tuple[Symbol, ...]]],
    bases: Mapping[str, tuple[str, ...]],
    called: Collection[str],
) -> Header:
    """The types that are *declared*, each symbol with where it is written out, and the
    functions of a name in *called*. A category is an extension."""
    types: dict[str, list[Symbol]] = {}
    aliases: dict[str, TRef] = {}
    members: dict[str, dict[tuple[str, str], Member]] = {}
    for symbol, written in declared:
        if not _is_seen(symbol):
            continue
        owner = _owner(symbol)
        # ``fetch:then:`` is ``fetch(_:then:)`` in Swift.
        name = symbol.name.partition(":")[0]
        if owner is not None:
            if owner != FILE or name in called:
                held = members.setdefault(owner, {})
                held |= {k: m for k, m in _members(symbol, name, written) if k not in held}
            if symbol.parent_name is None and owner != FILE:
                types.setdefault(owner, [])
        elif _is_type(symbol):
            types.setdefault(name, []).extend(written or (symbol,))
            aliases[_renamed(symbol) or name] = ("n", name, (), None)
    made = [TypeDecl(FILE, "package", members=tuple(members.get(FILE, {}).values()))]
    made += [TypeDecl(new, "typealias", bases=(old,), target=old) for new, old in aliases.items() if new != old[1]]
    made += _types(types, bases, members)
    return Header(tuple(made))


def _types(
    types: Mapping[str, list[Symbol]],
    bases: Mapping[str, tuple[str, ...]],
    members: Mapping[str, dict[tuple[str, str], Member]],
) -> Iterator[TypeDecl]:
    for name, found in types.items():
        above = tuple(("n", base, (), None) for base in bases.get(name, ()))
        own = tuple(members.get(name, {}).values())
        id_ = found[0].id if found else None
        yield TypeDecl(name, "class", bases=above, members=own, symbol_id=id_)
    for owner, held in members.items():
        extended, category, _ = owner.partition("(")
        if category:
            target = ("n", extended, (), None)
            yield TypeDecl(f"<{owner}>", "impl", members=tuple(held.values()), target=target)


def _is_type(symbol: Symbol) -> bool:
    return symbol.kind in _TYPES and symbol.language not in _FUNCTIONS_ONLY and "(" not in symbol.name


def _is_seen(symbol: Symbol) -> bool:
    """What is private to a file stays there, but one in a header is in each that reads it."""
    return symbol.visibility != "private" or _in_header(symbol)


def _owner(symbol: Symbol) -> str | None:
    """The type Swift finds *symbol* in, :data:`FILE` for a function outside of any. None for
    what is no member and for what Swift does not see."""
    if symbol.parent_name is not None:
        return None if symbol.language in _FUNCTIONS_ONLY else symbol.parent_name
    if symbol.kind != "function":
        return None
    if symbol.language != "kotlin":
        return FILE
    # What a file declares outside any class is in one named after it.
    stem = PurePosixPath(file_of_symbol(symbol.id)).stem
    return f"{stem[:1].upper()}{stem[1:]}Kt"


def _in_header(symbol: Symbol) -> bool:
    return file_of_symbol(symbol.id).endswith(".h")


def _renamed(symbol: Symbol) -> str | None:
    """The name a header gives *symbol* for Swift."""
    found = _SWIFT_NAME.search(symbol.signature or "")
    return found[1] if found is not None else None


def _swift_names(symbol: Symbol, name: str) -> list[str]:
    """What Swift may call the method *name* of Objective-C: it takes ``SimperiumKey`` of
    ``noteWithSimperiumKey:`` as a label, and leaves the ``Manager`` out of the
    ``sharedManager`` of an ``SPManager`` that gives one."""
    if (given_name := _renamed(symbol)) is not None:
        return [given_name]
    if symbol.language != "objectivec" or symbol.kind != "method":
        return [name]
    words = _WORDS.findall(name)
    if ":" in symbol.name:
        at = max((i for i, w in enumerate(words) if w.lower() in _PREPOSITIONS), default=0)
        return [name, "".join(words[:at])] if at else [name]
    given, _ = _result(symbol)
    around = (symbol.parent_name or "").partition("(")[0].strip()
    gives_one = given == SELF or (given is not None and given[1] == around)
    of_type = _WORDS.findall(around) if gives_one else []
    same = 0
    while same < min(len(words) - 1, len(of_type)) and words[-1 - same] == of_type[-1 - same]:
        same += 1
    return [name, "".join(words[:-same])] if same else [name]


def _members(
    symbol: Symbol, name: str, written: tuple[Symbol, ...]
) -> Iterator[tuple[tuple[str, str], Member]]:
    """What *symbol* is as a member: by each name Swift has for it, at each place."""
    if symbol.kind in _MEMBERS:
        for one in written or (symbol,):
            for shown in _swift_names(symbol, name):
                yield (shown, one.id), _member(shown, symbol, one.id)


def _member(name: str, symbol: Symbol, id_: str) -> Member:
    kind = _MEMBERS[symbol.kind]
    written, static = _result(symbol)
    mods = ("static",) if static else ()
    # ``- (void)play`` takes nothing, and ``play(x)`` is another one: ``playItem:``.
    bare = symbol.language == "objectivec" and symbol.kind == "method" and ":" not in symbol.name
    params = _ANY if kind == "function" and not bare else ()
    return Member(name, kind, params, ret=written, mods=mods, symbol_id=id_)


def _result(symbol: Symbol) -> tuple[TRef, bool]:
    """The type a declaration of Objective-C gives, None where Swift has another one for
    it, and whether the class itself has it."""
    if symbol.language != "objectivec":
        return None, False
    found = _RESULT.match(_MACRO.sub("", symbol.signature or ""))
    if found is None:
        return None, False
    static = found["sign"] == "+" or "class" in re.findall(r"\w+", found["attributes"] or "")
    written = _QUALIFIERS.sub("", found["method"] or found["property"] or "").strip()
    if written == "instancetype":
        return SELF, static
    if written in _BRIDGED:
        return ("n", _BRIDGED[written], (), None), static
    name = _POINTER.fullmatch(written)
    return (("n", name[1], (), None) if name is not None else None), static
