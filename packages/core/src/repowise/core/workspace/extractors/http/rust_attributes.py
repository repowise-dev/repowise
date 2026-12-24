"""The arguments of a Rust attribute such as ``#[utoipa::path(get, path = "/x")]``, and
the item it stands on.

Names and brackets are read from the code with its comments and strings blanked, so an
attribute in a comment, or a bracket in a description, is not taken for one.
"""

from __future__ import annotations

import re

from repowise.core.rust_test_code import rust_code, rust_item_end

from .rust_mounts import _close, _comma

_ARG_RE = re.compile(r"\s*(?P<name>\w+)\s*(?P<eq>=)?")
# A string without escapes, plain or raw.
_LITERAL_RE = re.compile(
    r'"(?P<plain>[^"\\]*)"|r(?P<hashes>#*)"(?P<raw>.*?)"(?P=hashes)', re.DOTALL
)
_NEXT_ATTR_RE = re.compile(r"\s*#(?=\[)")
#: A function, for :func:`attributed`: its ``name``, and ``fn`` where it starts.
FUNCTION_RE = re.compile(
    r"\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:(?:default|const|async|unsafe|extern)\s+)*"
    r"(?P<fn>fn\s+(?P<name>\w+))"
)


def attribute_args(source: str, opened: int) -> list[tuple[str, str]]:
    """The name and the value of each argument from the bracket at *opened* to the one
    closing it. A name may come more than once.

    ``get, path = "/x"`` is ``[("get", ""), ("path", '"/x"')]`` and ``method(get, head)``
    is ``[("method", "(get, head)")]``.
    """
    code = rust_code(source)
    out: list[tuple[str, str]] = []
    pos, close = opened + 1, _close(code, opened)
    while pos < close:
        comma = _comma(code, pos, close)
        end = comma if comma >= 0 else close
        if arg := _ARG_RE.match(code, pos, end):
            value = code[arg.end() : end].strip()
            if arg["eq"] and not value:  # nothing but a string, which *code* has blanked
                value = source[arg.end() : end].strip()
            out.append((arg["name"], value))
        pos = end + 1
    return out


def literal(value: str | None) -> str | None:
    """The text of *value* when it is a string written out, else None."""
    m = _LITERAL_RE.match(value or "")
    if m is None:
        return None
    return m["plain"] if m["plain"] is not None else m["raw"]


def attributed(source: str, offset: int, item: re.Pattern[str]) -> re.Match[str] | None:
    """What the attribute whose ``[`` is at *offset* stands on, past any others between
    them, when it is an *item*."""
    code = rust_code(source)
    pos = rust_item_end(code, offset, "[")
    while attr := _NEXT_ATTR_RE.match(code, pos):
        pos = rust_item_end(code, attr.end(), "[")
    return item.match(code, pos)
