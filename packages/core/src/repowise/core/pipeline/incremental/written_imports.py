"""What an edited file's switched imports change in the types other files read.

``pt: Item`` names another class once its file imports ``Item`` from elsewhere,
with no letter of the declaration edited. The names an edit binds to something
else are found here, and then the declarations whose written type spells one.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable, Collection, Iterator, Mapping
from typing import Any

_WORD = re.compile(r"(?!\d)[\w$]+")
_MEMBER = re.compile(r"\.\s*((?!\d)[\w$]+)")
# A Go import is read only off a selector: ``util.Item``.
_GO_PACKAGE = re.compile(r"([^\W\d]\w*)\s*\.")

_CALLABLE_KINDS = frozenset({"function", "method"})
# A bare word in their parameter lists names the parameter, not a type.
_UNTYPED_PARAMETERS = frozenset({"python", "typescript", "javascript"})
_PARAMETER = re.compile(
    r"(?P<lead>[\s*.]*(?:(?:public|private|protected|readonly|override)\s+)*)(?P<name>(?!\d)[\w$]+)\s*"
    r"(?P<next>\??\s*:(?!:)|=(?!>)|$)"
)

#: One import binding: ``(local name, exported name, index of its import)``.
Binding = tuple[str, str | None, int]


def switched_bindings(before: Any, after: Any) -> tuple[tuple[Binding, ...], tuple[Binding, ...]]:
    """The bindings only *before* has, and the ones only *after* has."""

    def bindings(parsed: Any) -> dict[tuple, Binding]:
        return {
            (imp.module_path, b.local_name, b.exported_name): (b.local_name, b.exported_name, index)
            for index, imp in enumerate(parsed.imports)
            for b in imp.bindings
            if b.local_name
        }

    old, new = bindings(before), bindings(after)
    return (
        tuple(old[key] for key in old.keys() - new.keys()),
        tuple(new[key] for key in new.keys() - old.keys()),
    )


def rebound_names(
    switched: tuple[Collection[Binding], Collection[Binding]],
    targets: tuple[list[tuple[str, ...]], list[tuple[str, ...]]],
    in_repo: Callable[[str], bool],
    names_of: Callable[[Collection[str]], Collection[str]],
) -> set[str]:
    """The local names *switched* binds to something else in the repository.

    *targets* holds each import's targets on either side. Every package
    outside the repository counts as the same one: no file of the repository
    is read through it. A ``*`` binds what *names_of* its targets says.
    """
    sides: list[dict[str, set[Any]]] = []
    for bindings, found in zip(switched, targets, strict=True):
        meaning: dict[str, set[Any]] = defaultdict(set)
        for local, exported, index in bindings:
            files = tuple(path for path in found[index] if in_repo(path))
            if local == "*":
                for name in names_of(files):
                    meaning[name].add((files, name))
            else:
                meaning[local].add((files, exported) if files else None)
        sides.append(meaning)
    old, new = sides
    return {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)}


def _without_parameter_names(signature: str, language: str) -> str:
    """*signature* with the names of its own parameters blanked, its types kept."""
    head, paren, rest = signature.partition("(")
    # Type parameters may hold a parenthesis of their own, and a call on the
    # right of ``=`` holds arguments.
    assigned = re.sub(r"=\s*(async\s*)?(function\b[\s*\w$]*)?$", "", head)
    if not paren or "<" in head or "[" in head or "=" in assigned:
        return signature
    out, depth, start = [head, paren], 1, 0
    for index, char in enumerate(rest):
        if char in "([{<":
            depth += 1
        elif char in ")]}" or (char == ">" and rest[index - 1] not in "=-"):
            depth -= 1
        if depth == 0 or (depth == 1 and char == ","):
            out += [_without_name(rest[start:index], language), char]
            start = index + 1
            if depth == 0:
                break
    return "".join(out) + rest[start:]


def _without_name(parameter: str, language: str) -> str:
    match = _PARAMETER.match(parameter)
    if match is None or (language not in _UNTYPED_PARAMETERS and ":" not in match["next"]):
        return parameter
    return parameter[match.end("name") :]


def _written_types(
    parsed: Any, recorded: Mapping[str, Mapping[str, str | None]]
) -> Iterator[tuple[str, str]]:
    """``(name, text)`` for each signature, base class and *recorded* field type."""
    for sym in parsed.symbols:
        text = sym.signature or ""
        if sym.kind in _CALLABLE_KINDS:
            text = _without_parameter_names(text, parsed.file_info.language)
        yield sym.name, text
    for rel in parsed.heritage:
        yield rel.child_name, rel.parent_name or ""
    for declared in recorded.values():
        for name, text in declared.items():
            if text:
                yield name, text


def declared_through(
    names: Collection[str],
    members: Collection[str],
    parsed: Any,
    recorded: Mapping[str, Mapping[str, str | None]],
) -> set[str]:
    """What a file declares, symbols and *recorded* fields, with a changed name in its type.

    That is one of *names* where an import can stand, or one of *members* read
    off something: a file that imports the module writes ``module.Item``.
    """
    names, members = set(names), set(members)
    spelled = _GO_PACKAGE if parsed.file_info.language == "go" else _WORD
    return {
        name
        for name, text in _written_types(parsed, recorded)
        if not names.isdisjoint(spelled.findall(text))
        or not members.isdisjoint(_MEMBER.findall(text))
    }
