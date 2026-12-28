"""Swift declarations: argument labels, parameter types as an id spells them, local functions."""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache
from typing import TYPE_CHECKING, NamedTuple

from ..python_local_refs import local_ref_key
from ..return_types import signature_parameters

if TYPE_CHECKING:
    from tree_sitter import Node

    from ..models import Symbol

#: Declarations that take a parameter list, which the grammar gives no node of its own.
CALLABLE_NODES = frozenset(
    {"function_declaration", "protocol_function_declaration", "subscript_declaration"}
)
# Bodies that have no name of their own, by the word that declares them.
_UNNAMED_BODIES = {
    "init_declaration": "init",
    "deinit_declaration": "deinit",
    "subscript_declaration": "subscript",
}
_TYPES = frozenset({"class_declaration", "protocol_declaration"})
_NAMED_BODIES = frozenset({"function_declaration", "property_declaration", *_UNNAMED_BODIES})


def parameter_list(declaration: Node, written: bytes = b"") -> str:
    """``(_ a: Int, of b: [String])`` on one line, or ``""`` when the list is not closed.
    *written* is the file before words the grammar has no rule for were blanked."""
    start = declaration.start_byte
    text = written[start : declaration.end_byte] or declaration.text
    kept: list[bytes] = []
    end: int | None = None
    for child in declaration.children:
        if end is None and child.type != "(":
            continue
        if end is not None:
            kept.append(text[end - start : child.start_byte - start])
        if "comment" not in child.type:
            kept.append(text[child.start_byte - start : child.end_byte - start])
        if child.type == ")":
            listed = " ".join(b"".join(kept).decode("utf-8", errors="replace").split())
            return re.sub(r"(?<=\() | (?=\)$)", "", listed)
        end = child.end_byte
    return ""


def returned_type(declaration: Node, written: bytes = b"") -> str:
    """The type behind the ``->`` of *declaration* with its blanked words, see above."""
    gives = declaration.child_by_field_name("return_type")
    if gives is None:
        return ""
    arrow = next((c for c in declaration.children if c.type == "->"), gives)
    start = arrow.end_byte if arrow is not gives else gives.start_byte
    text = written[start : gives.end_byte] or gives.text or b""
    return " ".join(text.decode("utf-8", errors="replace").split())


def lexical_owner(node: Node) -> str | None:
    """The scopes around a function that sits inside another body, joined by ``::``.

    None for a member of a type, for a top-level function, and for one inside a
    local type, which is no symbol itself.
    """
    if is_displaced(node):
        return None
    names: list[str] = []
    ancestor = node.parent
    while ancestor is not None:
        if ancestor.type in _TYPES:
            if not names or in_body(ancestor):
                return None
            names.append(_declared_name(ancestor))
            break
        if ancestor.type in _NAMED_BODIES and not (
            ancestor.type == "property_declaration" and in_body(ancestor)
        ):
            names.append(_UNNAMED_BODIES.get(ancestor.type) or _declared_name(ancestor))
        ancestor = ancestor.parent
    return "::".join(reversed(names)) if names and all(names) else None


def is_displaced(node: Node) -> bool:
    """Whether *node* is a member the tree holds inside the member before it.

    The grammar loses a closing brace now and then. A member then starts no further
    right than the function around it.
    """
    ancestor = node.parent
    while ancestor is not None and ancestor.type not in _TYPES:
        if ancestor.type in CALLABLE_NODES or ancestor.type in _UNNAMED_BODIES:
            first = node  # its modifiers may stand in front of it
            while (before := first.prev_sibling) and before.end_point[0] == node.start_point[0]:
                first = before
            return 0 < first.start_point[1] <= ancestor.start_point[1]
        ancestor = ancestor.parent
    return False


def _declared_name(declaration: Node) -> str:
    name = declaration.child_by_field_name("name")
    return name.text.decode("utf-8", errors="replace") if name is not None else ""


def in_body(node: Node) -> bool:
    """Whether *node* is local to a function, an accessor or a closure."""
    ancestor = node.parent
    while ancestor is not None:
        if ancestor.type in ("class_body", "enum_class_body", "protocol_body"):
            return False
        if ancestor.type in _BODIES:
            return True
        ancestor = ancestor.parent
    return False


_BODIES = frozenset(
    {"function_body", "lambda_literal", "computed_property", "willset_didset_block"}
)


class Parameter(NamedTuple):
    label: str | None  # what a call writes, None for ``_``
    type: str  # as written, without its default
    optional: bool  # has a default
    variadic: bool
    autoclosure: bool = False  # takes the value a closure gives, never the closure


_ATTRIBUTE = re.compile(r"@\w+(?:\([^()]*\))?\s*")
_OWNERSHIP = re.compile(
    r"\b(?:inout|borrowing|consuming|sending|isolated|__owned|__shared|some|any)\b\s*"
)


def _split_top(text: str, separator: str) -> tuple[str, str]:
    """*text* before and after the first *separator* outside brackets."""
    depth = 0
    for index, char in enumerate(text):
        if char == separator and depth == 0:
            return text[:index], text[index + 1 :]
        if char in "([{<":
            depth += 1
        elif char in ")]}" or _closes_angle(text, index):
            depth -= 1
    return text, ""


def _closes_angle(text: str, index: int) -> bool:
    return text[index] == ">" and text[index - 1 : index] != "-"


_STRING_START = re.compile(r'(?<!#)(#*)("""|")')
#: What the type arguments of a call are written with: ``Dictionary<String, Int>()``.
_IN_TYPE_ARGUMENTS = re.compile(r"[\w\s.,:?!&@()\[\]<>-]")


def _blank_strings(text: str) -> str:
    """*text* with each string literal emptied.

    One in a default value may hold the commas and brackets that delimit parameters.
    Behind one that does not end nothing can be told apart.
    """
    kept = []
    at = 0
    while start := _STRING_START.search(text, at):
        end = _string_end(text, start)
        if end is None:
            break
        kept.append(text[at : start.start()] + '""')
        at = end
    return "".join(kept) + text[at:]


@lru_cache(maxsize=4096)
def _without_defaults(signature: str) -> str:
    """*signature* with ``0`` for each default value: in ``1 < 2`` no bracket opens."""
    text = _blank_strings(signature)
    at = text.find("(")
    if at < 0 or "=" not in text:
        return text
    kept: list[str] = []
    begun = depth = 0
    while at < len(text):
        char = text[at]
        if char == "=" and depth == 1:
            kept.append(f"{text[begun:at]}= 0")
            begun = at = _default_end(text, at + 1)
            continue
        depth += (char in "([{") - (char in ")]}")
        at += 1
        if depth == 0:
            break
    return "".join(kept) + text[begun:]


def _default_end(text: str, at: int) -> int:
    """Where the default value from *at* on ends: at its comma, or at the end of the list."""
    depth = 0
    while at < len(text):
        char = text[at]
        if depth == 0 and char in ",)":
            return at
        depth += (char in "([{") - (char in ")]}")
        at = _type_arguments_end(text, at) if char == "<" else at + 1
    return at


def _type_arguments_end(text: str, at: int) -> int:
    """Behind the type arguments that the ``<`` at *at* opens, or behind it where it compares."""
    if not text[at - 1].isalnum():
        return at + 1
    depth = 0
    for index in range(at, min(at + 300, len(text))):
        if not _IN_TYPE_ARGUMENTS.match(text[index]):
            break
        depth += (text[index] == "<") - _closes_angle(text, index)
        if depth == 0:
            return index + 1
    return at + 1


def _string_end(text: str, start: re.Match[str]) -> int | None:
    """Where the literal opened by *start* ends, None when it does not.

    An interpolation, ``\\(..)``, may hold literals of its own.
    """
    # The literals and interpolations open at this point, the latter as a bracket depth.
    inside: list[re.Match[str] | int] = [start]
    at = start.end()
    while at < len(text):
        innermost = inside[-1]
        if isinstance(innermost, int):
            if nested := _STRING_START.match(text, at):
                inside.append(nested)
                at = nested.end()
                continue
            inside[-1] = innermost + {"(": 1, ")": -1}.get(text[at], 0)
            at += 1
            if inside[-1] == 0:
                inside.pop()
            continue
        hashes, quotes = innermost.groups()
        if text.startswith(quotes + hashes, at):
            at += len(quotes + hashes)
            inside.pop()
            if not inside:
                return at
        elif text.startswith("\\" + hashes, at):
            at += 1 + len(hashes)
            if text.startswith("(", at):
                inside.append(0)
            else:
                at += 1
        else:
            at += 1
    return None


@lru_cache(maxsize=4096)
def parameters(signature: str) -> tuple[Parameter, ...] | None:
    """The parameters of a stored signature, None when it holds no closed list."""
    pieces = signature_parameters(_without_defaults(signature))
    if pieces is None:
        return None
    found = []
    for piece in pieces:
        head, rest = _split_top(_ATTRIBUTE.sub("", piece).strip(), ":")
        written, default = _split_top(rest, "=")
        names = head.split()
        label = names[0].strip("`") if names else "_"
        type_ = written.strip()
        found.append(
            Parameter(
                None if label == "_" else label,
                type_.removesuffix("...").strip(),
                bool(default.strip()),
                type_.endswith("..."),
                "@autoclosure" in piece,
            )
        )
    return tuple(found)


_ARROW_EFFECTS = re.compile(r"\)\s*(?:async\b|rethrows\b|throws\b(?:\s*\([^()]*\))?|\s)*->")


def erased_type(written: str) -> str:
    """``[String: Int]?`` -> ``[String:Int]?``, ``(Int) throws -> Bool`` -> ``Function1``.

    Type arguments stay, since Swift overloads on them. No ``.``, ``(`` or ``/``
    is left, which id consumers split on.
    """
    text = _OWNERSHIP.sub("", _ATTRIBUTE.sub("", written)).strip()
    text = _ARROW_EFFECTS.sub(")->", text)
    while (opened := text.find("(")) >= 0:
        closed = _closing(text, opened)
        inside = text[opened + 1 : closed]
        parts = _comma_parts(inside)
        after = text[closed + 1 :]
        if after.startswith("->"):
            text = f"{text[:opened]}Function{len(parts)}{_after_type(after[2:])}"
        elif len(parts) == 1:
            text = f"{text[:opened]}{parts[0]}{after}"
        else:
            text = f"{text[:opened]}Tuple{len(parts)}{after}"
    return re.sub(r"[./#]", "_", re.sub(r"\s*([^\w\s])\s*", r"\1", text).replace(" ", "_")).replace(
        ")", ""
    )


def _whole_type(written: str) -> str:
    """:func:`erased_type` with functions and tuples in full: ``(Int) -> Bool`` is
    ``<Int>->Bool``."""
    text = _OWNERSHIP.sub("", _ATTRIBUTE.sub("", written)).strip()
    text = re.sub(r"\s*([^\w\s])\s*", r"\1", text).replace(" ", "_")
    return re.sub(r"[./#]", "_", text.replace("(", "<").replace(")", ">"))


def _closing(text: str, opened: int) -> int:
    depth = 0
    for index in range(opened, len(text)):
        depth += {"(": 1, ")": -1}.get(text[index], 0)
        if depth == 0:
            return index
    return len(text)


def _comma_parts(text: str) -> list[str]:
    parts = []
    rest = text
    while rest.strip():
        part, rest = _split_top(rest, ",")
        parts.append(part.strip())
    return parts


def _after_type(text: str) -> str:
    """What follows the type *text* starts with: from its closing bracket or comma on."""
    depth = 0
    for index, char in enumerate(text):
        if depth == 0 and (char in ")],}" or _closes_angle(text, index)):
            return text[index:]
        if char in "([{<":
            depth += 1
        elif char in ")]}" or _closes_angle(text, index):
            depth -= 1
    return ""


def seen_by_callers(signature: str) -> str:
    """*signature* without what no caller sees: attributes and the text of defaults."""
    listed = parameters(signature)
    if listed is None:
        return signature
    signature = _without_defaults(signature)
    opened = signature.index("(")
    return f"{signature[:opened]}{[tuple(p) for p in listed]}{signature[_closing(signature, opened) + 1 :]}"


def spelled_parameters(signature: str, *, whole: bool = False) -> list[str]:
    """``["_:Int", "of:[String]"]``: what an id holds of each parameter, its label first.
    *whole*: with what a function in it takes and gives."""
    spelled = _whole_type if whole else erased_type
    return [
        f"{p.label or '_'}:{spelled(p.type)}{'[]' if p.variadic else ''}"
        for p in parameters(signature) or ()
    ]


def local_refs(symbols: Iterable[Symbol], src: str) -> frozenset[str]:
    """The key of each local function whose name the file reads outside the function itself.

    By word, so a namesake elsewhere counts too: a function handed on as a value draws no edge.
    """
    starts: list[int] | None = None
    found = set()
    for symbol in symbols:
        if symbol.kind != "function" or symbol.parent_name is None:
            continue
        if starts is None:
            starts = [0, *(m.end() for m in re.finditer("\n", src)), len(src)]
        word = re.compile(rf"(?<![\w.]){re.escape(symbol.name)}(?!\w)")
        end = starts[min(symbol.end_line, len(starts) - 1)]
        if word.search(src, 0, starts[symbol.start_line - 1]) or word.search(src, end):
            found.add(local_ref_key(symbol.parent_name, symbol.name))
    return frozenset(found)


_DIRECTIVE_RE = re.compile(rb"^[ \t]*#(if|elseif|else|endif)\b([^\r\n]*)", re.MULTILINE)
# What a build with a current compiler, for a full system of 64 bits, answers.
_SETTLED = (
    (re.compile(r"(?:compiler|swift)\(>=[\d.]+\)|_pointerBitWidth\(_64\)"), "true"),
    (re.compile(r"(?:compiler|swift)\(<[\d.]+\)|_pointerBitWidth\(_32\)"), "false"),
    (re.compile(r"\$Embedded|hasFeature\(Embedded\)"), "false"),
)


def _condition(written: str) -> bool | None:
    """Whether an ``#if`` condition holds, None where the build decides."""
    text = written.partition("//")[0]
    for pattern, value in _SETTLED:
        text = pattern.sub(value, text)
    if "(" in text:
        return None
    either: bool | None = False
    for part in text.split("||"):
        values = [_atom(atom.strip()) for atom in part.split("&&")]
        both = False if False in values else None if None in values else True
        if both:
            return True
        either = None if both is None else either
    return either


def _atom(text: str) -> bool | None:
    if text.startswith("!"):
        inner = _atom(text[1:].strip())
        return None if inner is None else not inner
    return {"true": True, "false": False}.get(text)


def arms_left_out(source: bytes) -> list[range]:
    """The lines of the ``#if`` arms that no usual build compiles."""
    left: list[range] = []
    # Per open ``#if``: whether an arm before was taken, whether this one is out, its line.
    around: list[tuple[bool | None, bool, int]] = []
    line, at = 1, 0
    for found in _DIRECTIVE_RE.finditer(source):
        line += source.count(b"\n", at, found.start())
        at = found.start()
        word = found[1]
        if word == b"if":
            taken: bool | None = False
        elif not around:
            continue
        else:
            taken, is_out, start = around.pop()
            if is_out:
                left.append(range(start, line))
            if word == b"endif":
                continue
        holds = True if word == b"else" else _condition(found[2].decode("utf-8", "replace"))
        is_out = taken is True or holds is False
        if holds is not False and taken is not True:
            taken = True if holds else None
        around.append((taken, is_out, line))
    return left
