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
_IGNORE = re.compile(
    _STRING + rb"|<!--.*?-->|<(script|style)\b[^>]*>.*?</\1\s*>|/\*.*?\*/|(?m:(?:^|[ \t])//[^\n]*)",
    re.I | re.S,
)
_CONTROL = re.compile(rb"(?m)^[ \t]*(?:}\s*else\s+)?(?:if|for|switch)\s+([^{\n]+)\{")
_HELPER = re.compile(rb"(?<![\w.])\w+(?:\.\w+)*\s*\(")
_SITE = re.compile(rb"(?<![\w.])@(?P<name>\w+(?:\.\w+)*)\s*\(|\{")
_BLOCK = re.compile(rb"[ \t]*\{")
_BLANK = re.compile(rb"[^\r\n]")


def _close(source: bytes, start: int, end: int) -> int | None:
    """Exclusive end of a balanced call or component in the masked source."""
    opening = source[start : start + 1]
    closing = b")" if opening == b"(" else b"}"
    depth = 0
    for token in _DELIM.finditer(source, start, end):
        if token[0] == opening:
            depth += 1
        elif token[0] == closing:
            depth -= 1
            if depth == 0:
                return token.end()
    return None


def _copy_calls(source: bytes, visible: bytes, out: bytearray, start: int, end: int) -> None:
    """Keep the outer call intact so the Go parser also sees its arguments."""
    while helper := _HELPER.search(visible, start, end):
        stop = _close(visible, helper.end() - 1, end)
        if stop is None:
            break
        out[helper.start() : stop] = source[helper.start() : stop]
        if source[stop] not in b"\r\n":
            out[stop] = ord(";")
        start = stop


def _body(source: bytes, visible: bytes, out: bytearray, start: int, end: int) -> None:
    out[start:end] = _BLANK.sub(b" ", source[start:end])
    blocks = set()
    for control in _CONTROL.finditer(visible, start, end):
        blocks.add(control.end() - 1)
        _copy_calls(source, visible, out, control.start(1), control.end(1))

    pos = start
    while site := _SITE.search(visible, pos, end):
        pos = site.end()
        if site.start() in blocks:
            continue
        stop = _close(visible, pos - 1, end)
        if stop is None:
            break
        if site["name"]:
            _copy_calls(source, visible, out, site.start("name"), stop)
            if child := _BLOCK.match(visible, stop, end):
                blocks.add(child.end() - 1)
        else:
            _copy_calls(source, visible, out, pos, stop - 1)
        pos = stop


def prepare_templ_source(source: bytes) -> bytes:
    out = bytearray(source)
    visible = _IGNORE.sub(lambda m: _BLANK.sub(b" ", m[0]), source)
    cursor = 0
    for header in _HEADER.finditer(visible):
        if header.start() < cursor:
            continue
        signature = _close(visible, header.end() - 1, len(source))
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
