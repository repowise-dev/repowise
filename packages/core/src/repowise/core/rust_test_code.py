"""Which parts of a Rust file are test code.

Rust keeps unit tests beside the code they test, so no path rule sees them. An
item is test code when an attribute above it says so, and everything inside is too.
"""

from __future__ import annotations

import re
from functools import lru_cache

#: The tree-sitter kinds of the items such an attribute marks. A ``mod`` or ``impl``
#: is test code to its end, with any function in it that carries no attribute.
TEST_ITEM_KINDS = frozenset({"function_item", "mod_item", "impl_item"})

# A cfg predicate that combines others: ``all(test, unix)``.
_CFG_GROUP_RE = re.compile(r"(all|any)\((.*)\)$")
#: A feature that turns test support on: ``any(test, feature = "test-util")``.
_TEST_FEATURE_RE = re.compile(
    r'feature="(?:[^"]*[-_])?test(?:s|ing|utils?)?(?:[-_][^"]*)?"$'  # not "testnet"
)

_ATTR_RE = re.compile(r"#(?=\[)")
_NEXT_ATTR_RE = re.compile(r"\s*#(?=\[)")
#: The same items in source text.
_ITEM_RE = re.compile(
    r"\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:(?:default|const|async|unsafe|extern)\s+)*(?:fn|mod|impl)\b"
)
# Comments, raw strings (a backslash there escapes nothing), strings and characters:
# read in one pass, as each can hold what opens another. A block comment may hold others,
# read here to one level.
# One left open runs to the end, so no later start reads the rest again.
_NOT_CODE_RE = re.compile(
    r"""//[^\n]*"""
    r"""|/\*(?:[^*/]|\*(?!/)|/(?!\*)|/\*(?:[^*]|\*(?!/))*(?:\*/|\Z))*(?:\*/|\Z)"""
    r"""|\b[bc]?r(#*)".*?(?:"\1|\Z)"""
    r"""|"(?:\\.|[^"\\])*(?:"|\\?\Z)"""
    r"""|'(?:\\.[^'\n]*|[^\\'])'""",
    re.DOTALL,
)
_NOT_NEWLINE_RE = re.compile(r"[^\n]")
_BRACKET_RE = re.compile(r"[\[({\])};]")


def attr_is_test(attr_text: str) -> bool:
    """True when a Rust attribute marks test-only code.

    Recognizes test-runner attributes (``#[test]``, ``#[tokio::test]``,
    ``#[rstest]`` …) whose name path ends in ``test``, and ``cfg`` gates that
    only a test build passes (``#[cfg(test)]``, ``#[cfg(all(test, unix))]``).
    ``#[cfg(not(test))]`` and ``#[cfg(any(test, unix))]`` gate code that ships.
    """
    t = "".join(attr_text.split())
    if t.startswith("#[") and t.endswith("]"):
        t = t[2:-1]
    if t.startswith("cfg("):
        return _needs_test(t[len("cfg(") : -1])
    return t.split("(", 1)[0].endswith("test")


def _needs_test(predicate: str) -> bool:
    """Whether the cfg *predicate*, without spaces, holds in a test build only."""
    group = _CFG_GROUP_RE.match(predicate)
    if group is None:
        return predicate == "test"
    parts = _split_args(group.group(2))
    needing = [p for p in parts if _needs_test(p)]
    if group.group(1) == "all":
        return bool(needing)
    return bool(needing) and all(p in needing or _TEST_FEATURE_RE.match(p) for p in parts)


def _split_args(args: str) -> list[str]:
    """*args* cut at its outermost commas."""
    parts, depth = [""], 0
    for c in args:
        depth += (c == "(") - (c == ")")
        if c == "," and depth == 0:
            parts.append("")
        else:
            parts[-1] += c
    return [p for p in parts if p]


@lru_cache(maxsize=16)
def rust_code(source: str) -> str:
    """Rust *source* with its comments, strings and characters blanked, offsets kept."""
    return _NOT_CODE_RE.sub(_blank, source)


def _blank(token: re.Match[str]) -> str:
    text = token.group()
    return _NOT_NEWLINE_RE.sub(" ", text) if "\n" in text else " " * len(text)


def rust_test_line_ranges(source: str) -> list[tuple[int, int]]:
    """The 1-indexed ``(first, last)`` lines of each test item in Rust *source*.

    A module declared here and written in its own file (``#[cfg(test)] mod tests;``)
    is only its declaration: that file's path is what says it is a test.
    """
    if "test" not in source:
        return []
    code = rust_code(source)
    out: list[tuple[int, int]] = []
    pos = 0
    while m := _ATTR_RE.search(code, pos):
        start, is_test = m.start(), False
        # Every attribute of one item, whichever of them marks it.
        while m is not None:
            pos = rust_item_end(code, m.end(), "[")
            is_test = is_test or attr_is_test(source[m.end() - 1 : pos])
            m = _NEXT_ATTR_RE.match(code, pos)
        if is_test and (item := _ITEM_RE.match(code, pos)):
            pos = rust_item_end(code, item.end())
            out.append((code.count("\n", 0, start) + 1, code.count("\n", 0, pos) + 1))
    return out


def rust_item_end(code: str, start: int, opener: str = "{") -> int:
    """Offset in *code*, a :func:`rust_code` text, past the first outermost *opener* block
    at or after *start*, or past a ``;`` that comes before one."""
    depth, body = 0, False
    for m in _BRACKET_RE.finditer(code, start):
        c = m.group()
        if c == ";":
            if depth == 0:
                return m.end()
        elif c in "[({":
            body = body or (depth == 0 and c == opener)
            depth += 1
        else:
            depth -= 1
            if depth < 0 or (depth == 0 and body):  # below 0: the block around it ended
                return m.end()
    return len(code)
