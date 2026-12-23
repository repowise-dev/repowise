"""Swift declarations: argument labels, parameter types as an id spells them, local functions."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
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


def parameter_list(declaration: Node) -> str:
    """``(_ a: Int, of b: [String])`` on one line, or ``""`` when the list is not closed."""
    text = declaration.text
    start = declaration.start_byte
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


@lru_cache(maxsize=4096)
def parameters(signature: str) -> tuple[Parameter, ...] | None:
    """The parameters of a stored signature, None when it holds no closed list."""
    pieces = signature_parameters(signature)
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
    opened = signature.index("(")
    return f"{signature[:opened]}{[tuple(p) for p in listed]}{signature[_closing(signature, opened) + 1 :]}"


def spelled_parameters(signature: str) -> list[str]:
    """``["_:Int", "of:[String]"]``: what an id holds of each parameter, its label first."""
    return [
        f"{p.label or '_'}:{erased_type(p.type)}{'[]' if p.variadic else ''}"
        for p in parameters(signature) or ()
    ]


def is_implicit_member(call: Node) -> bool:
    """Is this ``.f(x)``, a static member of whatever type the context expects?"""
    callee = call.children[0]
    return callee.type == "prefix_expression" and callee.children[0].type == "."


def runs_optional_closure(call: Node) -> bool:
    """Is this ``f?(x)`` or ``self.f?(x)``? What may be missing is a value, never a function."""
    callee = call.children[0]
    own = callee.type == "simple_identifier" or (
        callee.type == "navigation_expression" and callee.children[0].type == "self_expression"
    )
    return own and any(child.type == "?" for child in call.children)


class Labels(NamedTuple):
    """The argument labels of one call: those in parentheses, then its trailing closures'."""

    listed: tuple[str | None, ...]
    trailing: tuple[str | None, ...] = ()


def call_labels(suffix: Node | None) -> Labels | None:
    """The labels a ``call_suffix`` or ``constructor_suffix`` writes."""
    if suffix is None:
        return None
    listed: list[str | None] = []
    trailing: list[str | None] = []
    label: str | None = None
    for child in suffix.children:
        if child.type == "value_arguments":
            for argument in child.named_children:
                if argument.type == "value_argument":
                    name = argument.child_by_field_name("name")
                    listed.append(_label_text(name) if name is not None else None)
        elif child.type == "simple_identifier":
            label = _label_text(child)
        elif child.type == "lambda_literal":
            trailing.append(label)
            label = None
    return Labels(tuple(listed), tuple(trailing))


def _label_text(node: Node) -> str | None:
    text = node.text.decode("utf-8", errors="replace").strip().strip("`")
    return None if text == "_" else text


def admits(declared: Sequence[Parameter], call: Labels) -> bool:
    """Whether a function of these parameters can take a call written with these labels."""
    at = _listed_end(declared, call.listed)
    return at is not None and _trailing_fit(declared[at:], call.trailing)


def _listed_end(declared: Sequence[Parameter], labels: Iterable[str | None]) -> int | None:
    """The first parameter the listed arguments leave open; None when one fits nowhere."""
    at = 0
    in_variadic = False
    for label in labels:
        if in_variadic and label is None:
            continue
        in_variadic = False
        while at < len(declared) and declared[at].label != label:
            if not _may_be_left_out(declared[at]):
                return None
            at += 1
        if at == len(declared):
            return None
        in_variadic = declared[at].variadic
        at += 1
    return at


def _may_be_left_out(parameter: Parameter) -> bool:
    return parameter.optional or parameter.variadic


def _trailing_fit(left: Sequence[Parameter], closures: tuple[str | None, ...]) -> bool:
    if not closures:
        return all(map(_may_be_left_out, left))
    first, *others = closures
    for at, parameter in enumerate(left):
        # The first closure drops its parameter's label; the ones after it keep theirs.
        takes = not parameter.autoclosure and may_be_closure(parameter.type)
        if (first is None or parameter.label == first) and takes:
            end = _listed_end(left[at + 1 :], others)
            if end is not None and all(map(_may_be_left_out, left[at + 1 + end :])):
                return True
        if not _may_be_left_out(parameter):
            return False
    return False


# Types no closure literal converts to.
_NO_CLOSURE = re.compile(
    r"(?:Swift\.)?(?:U?Int(?:8|16|32|64)?|Double|Float|Bool|String|Substring|Character|Data|URL)\??"
    r"|\[.*\]\??",
    re.S,
)


def may_be_closure(written: str) -> bool:
    """Whether a parameter of this type may take a closure: a named type may be an alias of one."""
    return _NO_CLOSURE.fullmatch(_OWNERSHIP.sub("", written).strip()) is None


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
