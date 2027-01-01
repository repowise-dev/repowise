"""The prefix a JS or TS call takes from a function of its own file.

``fetch(`${teamBase(id)}/members`)`` names a route once ``teamBase`` is read. It is
read only when the function returns one written text: with two (a conditional) or a
computed one, the full path of the call is unknown.
"""

from __future__ import annotations

import re

from ..strings import match_paren

_LEADING_CALL_RE = re.compile(r"\$\{\s*(?P<name>[A-Za-z_$][\w$]*)\s*\(")
_AFTER_PARAMS_RE = re.compile(r"\s*(?::[^{;=]*)?(?:=>\s*)?")
_TEXT_RE = re.compile(r"""`(?P<template>[^`]*)`|(?P<quote>['"])(?P<plain>[^'"\n]*)(?P=quote)""")
_RETURN_RE = re.compile(r"\s*return\b[ \t]*")  # a line break ends the statement
# What may follow an arrow's text on a later line and still belong to it.
_GOES_ON_RE = re.compile(r"\s*[+?.\[(&|]")
_HOLE_RE = re.compile(r"\$\{([^{}]*)\}")
_ROOTED_RE = re.compile(r"/|https?://|\$\{")
# A hole that may hold several segments, or none that a route names.
_PATH_HOLE_RE = re.compile(r"(?:path|url|uri|endpoint|route)\)?$", re.IGNORECASE)
_WRITES_A_PATH_RE = re.compile(r"""[`'"](?:\$\{[^{}]*\}|https?://[^/'"`]+)?/[\w$]""")


def settle_prefix_call(content: str, url: str) -> tuple[str, bool]:
    """*url* with the call it starts with replaced by the text its function returns.

    *content* is the file without its comments. The second value is True when the
    function stays unread and writes a path: the call then reaches more than *url* shows.
    """
    m = _LEADING_CALL_RE.match(url)
    close = match_paren(url, m.end() - 1) if m else -1
    if m is None or close < 0 or not (rest := url[close + 1 :].lstrip()).startswith("}"):
        return url, False
    n = re.escape(m.group("name"))
    heads = list(
        re.finditer(
            rf"^(?P<inner>[ \t]*)(?P<words>(?:\w+[ \t]+)*?)"
            rf"(?:function\s+{n}\s*(?:<[^<>()]*>\s*)?|(?:const|let|var)\s+{n}\s*=\s*)\(",
            content,
            re.MULTILINE,
        )
    )
    bodies = [body for h in heads if (body := _function_body(content, h.end() - 1))]
    # A function inside another may not be the one this call sees, and an async one
    # returns no text.
    if len(heads) == 1 and bodies and not heads[0]["inner"] and "async" not in heads[0]["words"]:
        text = _only_text(*bodies[0])
        if text is not None:
            return text + rest[1:], False
    return url, any(_WRITES_A_PATH_RE.search(body) for body, _ in bodies)


def _function_body(content: str, paren: int) -> tuple[str, bool] | None:
    """The body of the function whose parameters open at *paren*, and whether it is a block."""
    close = match_paren(content, paren)
    if close < 0:
        return None
    start = _AFTER_PARAMS_RE.match(content, close + 1).end()
    if content[start : start + 1] != "{":
        end = content.find(";", start)
        return content[start : end if end >= 0 else len(content)], False
    end = match_paren(content, start, closer="}")
    return (content[start + 1 : end], True) if end >= 0 else None


def _only_text(body: str, is_block: bool) -> str | None:
    """The text *body* returns when that is all it does, its holes whole segments."""
    start = 0
    if is_block:
        returned = _RETURN_RE.match(body)
        if returned is None:
            return None
        start = returned.end()
    m = _TEXT_RE.match(body, start)
    if m is None:
        return None
    after = body[m.end() :]
    if is_block and after.strip() not in ("", ";"):
        return None
    if not is_block and after.strip() and (after.lstrip(" \t")[0] != "\n" or _GOES_ON_RE.match(after)):
        return None
    text = m.group("template") if m.group("template") is not None else m.group("plain")
    return text if _ROOTED_RE.match(text) and _holes_are_segments(text) else None


def _holes_are_segments(text: str) -> bool:
    lead = _HOLE_RE.match(text)
    path = text[lead.end() :] if lead else text
    if any(_PATH_HOLE_RE.search(hole.strip()) for hole in _HOLE_RE.findall(path)):
        return False
    segments = _HOLE_RE.sub("\0", path).split("/")
    return not any("${" in s or "?" in s or ("\0" in s and s != "\0") for s in segments)


__all__ = ["settle_prefix_call"]
