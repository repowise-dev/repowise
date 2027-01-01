"""Project templ components onto Go functions at original byte offsets.

Keep ordinary package-level Go, component signatures and calls. Flatten child
blocks, since their contents belong to the enclosing component. This is not
a renderer: markup, control flow and arbitrary text are not Go statements.
"""

from __future__ import annotations

import re

_HEADER = re.compile(rb"(?m)^(?P<indent>[ \t]*)templ[ \t]+[\w]+\s*\(")
_STRING = rb'"(?:[^"\\\n]|\\.)*"|`[^`]*`|' + rb"'(?:[^'\\\n]|\\.)'"
_DELIM = re.compile(rb"[(){}]")
_GO_COMMENT = rb"/\*.*?\*/|//[^\n]*"
_GO_IGNORE = re.compile(_STRING + b"|" + _GO_COMMENT, re.S)
_GO_DELIM = re.compile(_GO_IGNORE.pattern + rb"|[(){}]", re.S)
# templ recognizes comments at the start of a node. Once text has started,
# slashes are literal and can be followed by expressions or component calls.
_NODE_COMMENT = rb"(?m:(?:^|(?<=[>{})]))[ \t]*(?:" + _GO_COMMENT + rb"))"
_COMMENTS = rb"<!--.*?-->|<(script|style)\b[^>]*>.*?</\1\s*>|" + _NODE_COMMENT
# Text after an HTML tag can contain literal backticks. Consume that text
# before matching Go strings so a quote cannot swallow a later component.
_TEXT = rb"</?[a-z][\w:-]*(?:\s+[^<>{}]*?)?/?>[^<>{}@`]*`[^<>{}@]*"
_IGNORE = re.compile(_COMMENTS + b"|" + _TEXT + b"|" + _STRING, re.I | re.S)
_CONTROL = re.compile(rb"(?m)^[ \t]*(?:}\s*else\s+)?(?:if|for|switch)\b([^\n{]*)\{")
_ELSE = re.compile(rb"}\s*else\s*\{")
_CASE = re.compile(rb"(?m)^[ \t]*case\s+([^:\n]+):")
_HELPER = re.compile(rb"(?<![\w.])\w+(?:\.\w+)*\s*\(")
# In templ, href="{ url(x) }" is constant text. Only href={ url(x) } evaluates Go.
# Single-quoted HTML values can span more than one character, unlike Go runes.
_ATTRIBUTE = rb"""=\s*(?:"[^"]*"|'[^']*'|`[^`]*`)"""
_SITE = re.compile(
    _COMMENTS + b"|" + _ATTRIBUTE + rb"|(?<![\w.])@(?P<name>\w+(?:\.\w+)*)\s*\(|(?P<expr>\{)",
    re.S | re.I,
)
_BLOCK = re.compile(rb"[ \t]*\{")
_BLANK = re.compile(rb"[^\r\n]")


def _close(source: bytes, start: int, end: int, tokens: re.Pattern[bytes] = _DELIM) -> int | None:
    """Exclusive end of a balanced call or block, ignoring quoted delimiters."""
    opening = source[start : start + 1]
    closing = b")" if opening == b"(" else b"}"
    depth = 0
    for token in tokens.finditer(source, start, end):
        if token[0] == opening:
            depth += 1
        elif token[0] == closing:
            depth -= 1
            if depth == 0:
                return token.end()
    return None


def _copy_calls(source: bytes, out: bytearray, start: int, end: int) -> None:
    """Mask strings within the Go expression, not quotes in surrounding HTML text."""
    visible = _GO_IGNORE.sub(lambda m: _BLANK.sub(b" ", m[0]), source[start:end])
    pos = 0
    while helper := _HELPER.search(visible, pos):
        stop = _close(visible, helper.end() - 1, len(visible))
        if stop is None:
            break
        # The Go parser sees nested calls inside the outer call. Only consume
        # a blank separator, never a newline or the component's closing brace.
        span = slice(start + helper.start(), start + stop)
        out[span] = source[span]
        if out[start + stop] == ord(" "):
            out[start + stop] = ord(";")
        pos = stop


def _headers(source: bytes, visible: bytes, out: bytearray, start: int, end: int) -> set[int]:
    """Record which braces introduce markup blocks rather than Go expressions."""
    blocks = {match.end() - 1 for match in _ELSE.finditer(visible, start, end)}
    for control in _CONTROL.finditer(visible, start, end):
        blocks.add(control.end() - 1)
        _copy_calls(source, out, control.start(1), control.end(1))
    for arm in _CASE.finditer(visible, start, end):
        _copy_calls(source, out, arm.start(1), arm.end(1))

    return blocks


def _body(source: bytes, visible: bytes, out: bytearray, start: int, end: int) -> None:
    out[start:end] = _BLANK.sub(b" ", source[start:end])
    blocks = _headers(source, visible, out, start, end)
    pos = start
    while site := _SITE.search(source, pos, end):
        pos = site.end()
        if site.start() in blocks or site.lastgroup is None:
            continue
        stop = _close(source, pos - 1, end, _GO_DELIM)
        if stop is None:
            break
        if site["name"]:
            _copy_calls(source, out, site.start("name"), stop)
            if child := _BLOCK.match(visible, stop, end):
                blocks.add(child.end() - 1)
        else:
            _copy_calls(source, out, pos, stop - 1)
        pos = stop


def prepare_templ_source(source: bytes) -> bytes:
    out = bytearray(source)
    visible = _IGNORE.sub(lambda m: _BLANK.sub(b" ", m[0]), source)
    cursor = 0
    for header in _HEADER.finditer(visible):
        if header.start() < cursor:
            continue
        signature = _close(source, header.end() - 1, len(source), _GO_DELIM)
        if signature is None:
            continue
        opening = re.compile(rb"\s*\{").match(visible, signature)
        if not opening:
            continue
        start = opening.end()
        cursor = _close(visible, start - 1, len(source)) or 0
        if not cursor:
            continue
        end = cursor - 1
        keyword = header.start() + len(header["indent"])
        out[keyword : keyword + 5] = b"func "
        _body(source, visible, out, start, end)
    return bytes(out)
