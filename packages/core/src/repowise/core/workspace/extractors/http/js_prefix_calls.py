"""The prefix a JS or TS call takes from a function of its own file.

``fetch(`${teamBase(id)}/members`)`` names a route once ``teamBase`` is read. It is
read only when the function returns one written text: with two (a conditional) or a
computed one, the full path of the call is unknown.
"""

from __future__ import annotations

import re

from ..base import ScanContext
from ..js_scopes import constants_at
from ..langs import JS_TS
from ..strings import JS_SYNTAX, match_paren, resolve_string, string_constants

_LEADING_CALL_RE = re.compile(r"\$\{\s*(?:await\s+)?(?P<name>[A-Za-z_$][\w$]*)\s*\(")
_AFTER_PARAMS_RE = re.compile(r"\s*(?::[^{;=]*)?(?:=>\s*)?")
_TEXT_RE = re.compile(r"""`(?P<template>[^`]*)`|(?P<quote>['"])(?P<plain>[^'"\n]*)(?P=quote)""")
_RETURN_RE = re.compile(r"\s*return\b[ \t]*")  # a line break ends the statement
# What may follow an arrow's text on a later line and still belong to it.
_GOES_ON_RE = re.compile(r"\s*[-+?.\[(&|=!<>*%]")
_HOLE_RE = re.compile(r"\$\{([^{}]*)\}")
# `API`, `import.meta.env.API_URL`
_NAME_RE = re.compile(r"[A-Za-z_$][\w$]*(?:\.[\w$]+)*")
_ROOTED_RE = re.compile(r"/|https?://|\$\{")
# The holes that hold one segment: `id`, `team.id`, `encodeURIComponent(id)`.
_ONE_VALUE_RE = re.compile(
    r"(?:encodeURIComponent\(\s*)?(?P<name>[A-Za-z_$][\w$]*(?:\.[\w$]+)*)\s*\)?"
)
_PATH_HOLE_RE = re.compile(r"(?:path|url|uri|endpoint|route)\)?$", re.IGNORECASE)
_SETTING = (
    r"(?:(?:process|import\.meta)\.env[\w$.?!]*|(?:window\.)?location\.origin"
    r"|['\"`](?:https?://[^/'\"`]*/?)?['\"`])"
)
_HOST_VALUE_RE = re.compile(rf"{_SETTING}(?:\s*(?:\|\||\?\?)\s*{_SETTING})*")
_TYPE = r"(?::(?:[^=;\n]|=>)*?)?"  # of a declared name, a function type too
_LOCAL_NAME_RE = re.compile(r"(?<![\w$.])[A-Za-z_$][\w$]*")
_ONE_TEXT_RE = re.compile(r"""(['"`])[^'"`]*\1""")  # `'/v1'` with nothing added to it
_TEMPLATE_RE = re.compile(r"`[^`]*`")
_STRING_RE = re.compile(r"""(['"])[^'"\n]*\1""")
# `isDev ?`, `env === 'dev' ?`, `if (isDev)`
_CONDITION_RE = re.compile(
    r"""(?<![\w$.])[\w$.]+(?:\s*[!=]==?\s*(?:['"][^'"\n]*['"]|[\w$.]+))?\s*\?(?![.?])|\bif\s*\([^()]*\)"""
)
_WRITES_A_PATH_RE = re.compile(r"""[`'"](?:\$\{[^{}]*\}|https?://[^/'"`]+)?/[^\s/'"`]""")


def settle_prefix_call(ctx: ScanContext, url: str) -> tuple[str, bool]:
    """*url* with the call it starts with replaced by the text its function returns.

    The second value is True when the function stays unread and writes a path: the call
    then reaches more than *url* shows.
    """
    m = _LEADING_CALL_RE.match(url) if ctx.suffix in JS_TS else None
    close = match_paren(url, m.end() - 1) if m else -1
    if m is None or close < 0 or not (rest := url[close + 1 :].lstrip()).startswith("}"):
        return url, False
    content = ctx.uncommented
    name, arguments = m.group("name"), url[m.end() : close]
    heads = _heads(content, name)
    if _is_open(content, arguments) and _is_the_one_called(ctx, name, heads):
        body = _function_body(content, heads[0])
        text = _only_text(*body) if body else None
        text = text and _filled(content, heads[0].end() - 1, text)
        if text:
            return text + rest[1:], False
    if "}" in arguments:  # the brace would end the hole
        url = f"${{{name}()}}{rest[1:]}"
    return url, any(_writes_a_path(content, h) for h in heads)


def _heads(content: str, name: str) -> list[re.Match[str]]:
    """Where *content* declares *name*, each up to the parameters it opens, if it does."""
    declared = rf"function\s+{re.escape(name)}\s*(?:<[^<>()]*>\s*)?(?P<paren>\()"
    held = rf"(?:(?:const|let|var)\s+)?{re.escape(name)}\s*{_TYPE}=(?![=>])\s*(?P<arrow>\()?"
    head = rf"(?:^|(?<=[;{{}}]))(?P<inner>[ \t]*)(?P<words>(?:\w+[ \t]+)*?)(?:{declared}|{held})"
    return list(re.finditer(head, content, re.MULTILINE))


def _is_the_one_called(ctx: ScanContext, name: str, heads: list[re.Match[str]]) -> bool:
    """Whether a call of *name* surely runs the function of *heads*, and gets its text.

    A function inside another, or a parameter of the same name, may be the one the call sees,
    and an async one returns no text.
    """
    if len(heads) != 1 or heads[0]["inner"] or "async" in heads[0]["words"]:
        return False
    opens = heads[0]["paren"] or heads[0]["arrow"]
    return opens is not None and not _named_apart(ctx, re.escape(name), heads[0])


def _writes_a_path(content: str, head: re.Match[str]) -> bool:
    """Whether what *head* declares writes a path, or uses a name that may hold one."""
    opens = head["paren"] or head["arrow"]
    body = _function_body(content, head) if opens else None
    if body is not None:
        params, text = content[head.end() : match_paren(content, head.end() - 1)], body[0]
    else:  # `id => ...`: up to the next line that starts no further in
        end = re.compile(rf"\n(?={head['inner']}[\w$@}}])").search(content, head.end())
        params, _, text = content[head.end() : end.start() if end else len(content)].partition("=>")
        text = text or params
    text = _CONDITION_RE.sub("", text)
    if _WRITES_A_PATH_RE.search(text):
        return True
    written = [m.group() for m in _STRING_RE.finditer(text)]
    written += [_HOLE_RE.sub("", m.group()) for m in _TEMPLATE_RE.finditer(text)]
    if not all(map(_HOST_VALUE_RE.fullmatch, written)):
        return True  # `'./teams'`, or a word of its own
    names = set(_LOCAL_NAME_RE.findall(_STRING_RE.sub("", text)))
    return any(_names(params, name) or not _is_host(content, name) for name in names)


def _is_open(content: str, arguments: str) -> bool:
    """Whether the file writes no value for *arguments*: one may be a whole path
    (``'acme/web'``) or a segment with a route of its own (``'me'``)."""
    if re.search("['\"`/]", arguments):
        return False
    names = {n for m in _NAME_RE.findall(arguments) for n in (m, m.split(".")[0])}
    return not any(_values(content, n) or _is_taken_apart(content, n) for n in names)


def _named_apart(ctx: ScanContext, name: str, head: re.Match[str]) -> bool:
    """Whether the file names the function at *head* other than to declare or call it."""
    named = re.finditer(rf"(?<![\w$.]){name}(?![\w$])(?!\s*\()", ctx.uncommented)
    return any(
        not (head.start() <= m.start() < head.end() or ctx.in_string(m.start())) for m in named
    )


def _filled(content: str, paren: int, text: str) -> str | None:
    """*text*, of the function whose parameters open at *paren*, with the module's constants
    filled in. None unless it starts with a path or a host and its other holes are parameters."""
    params = content[paren : match_paren(content, paren)]
    if re.search("=(?!>)", params):
        return None  # a default value
    text = resolve_string(f"`{text}`", JS_SYNTAX, _module_constants(content, paren, params)) or ""
    lead = _HOLE_RE.match(text)
    if lead is not None and (_names(params, lead.group(1)) or not _is_host(content, lead.group(1))):
        return None
    path = text[lead.end() :] if lead else text
    holes = _HOLE_RE.findall(path)
    segments = _HOLE_RE.sub("\0", path).split("/")
    whole = not any("${" in s or "?" in s or ("\0" in s and s != "\0") for s in segments)
    return text if whole and all(_is_one_segment(h.strip(), params) for h in holes) else None


def _module_constants(content: str, paren: int, params: str) -> dict[str, str]:
    """The names the module gives one text, as the function with *params* at *paren* sees them."""
    constants = constants_at(string_constants(content, JS_SYNTAX), content, paren, JS_SYNTAX)
    return {
        name: value
        for name, value in constants.items()
        if not _names(params, name)
        and _is_top_level(content, name)
        and all(map(_ONE_TEXT_RE.fullmatch, _values(content, name)))
    }


def _is_one_segment(hole: str, params: str) -> bool:
    """Whether *hole* is one of *params*, and not one named for a whole path."""
    value = _ONE_VALUE_RE.fullmatch(hole)
    return value is not None and not _PATH_HOLE_RE.search(hole) and _names(params, value["name"])


def _names(text: str, name: str) -> bool:
    """Whether *text* has the name that *name* (``team.id``) starts with."""
    root = re.escape(name.strip().split(".")[0])
    return re.search(rf"(?<![\w$.]){root}(?![\w$])", text) is not None


def _is_top_level(content: str, name: str) -> bool:
    """Whether the module itself declares *name*, not a function of it."""
    declared = rf"^(?:export\s+)?(?:const|let|var)\s+{re.escape(name)}(?![\w$])"
    return re.search(declared, content, re.MULTILINE) is not None


def _is_host(content: str, name: str) -> bool:
    """Whether *name* is from elsewhere (an import, the environment), which a template written
    in the call takes for a host too, or the file gives it only hosts and settings."""
    name = name.strip()
    if not _NAME_RE.fullmatch(name):
        return False
    root = name.split(".")[0]
    given = [v for n in {name, root} for v in _values(content, n)]
    return not _is_taken_apart(content, root) and all(map(_HOST_VALUE_RE.fullmatch, given))


def _is_taken_apart(content: str, name: str) -> bool:
    """Whether *content* takes *name* out of an object or declares a function of that name."""
    name = re.escape(name)
    return bool(
        re.search(
            rf"[{{\[][^=;]*(?<![\w$.]){name}(?![\w$])[^=;]*[}}\]]\s*(?::[^=;]*)?=(?![=>])", content
        )
        or re.search(rf"\bfunction\s+{name}(?![\w$])", content)
    )


def _values(content: str, name: str) -> list[str]:
    """What *content* gives *name*, where it declares it and wherever it changes it."""
    given = rf"(?<![\w$.]){re.escape(name)}\s*{_TYPE}(?:[+|&?]{{1,2}})?=(?![=>])\s*([^;]*?)\s*(?:;|\n(?=\w)|\Z)"
    return [m.group(1) for m in re.finditer(given, content)]


def _function_body(content: str, head: re.Match[str]) -> tuple[str, bool] | None:
    """The body of the function at *head*, and whether it is a block."""
    close = match_paren(content, head.end() - 1)
    if close < 0:
        return None
    start = _AFTER_PARAMS_RE.match(content, close + 1).end()
    if content[start : start + 1] != "{":
        # Up to the next statement, which starts no further in than this one.
        ends = re.compile(rf";|\n(?={head['inner']}[\w$@}}])").search(content, start)
        return content[start : ends.start() if ends else len(content)], False
    end = match_paren(content, start, closer="}")
    return (content[start + 1 : end], True) if end >= 0 else None


def _only_text(body: str, is_block: bool) -> str | None:
    """The text *body* returns when that is all it does."""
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
    if (
        not is_block
        and after.strip()
        and (after.lstrip(" \t")[0] != "\n" or _GOES_ON_RE.match(after))
    ):
        return None
    text = m.group("template") if m.group("template") is not None else m.group("plain")
    return text if _ROOTED_RE.match(text) else None


__all__ = ["settle_prefix_call"]
