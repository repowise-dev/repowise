"""The HTTP verbs the options of a JS or TS client call name.

One reading for every client: ``fetch``, a wrapper around it, and the libraries
that take ``{ method }`` in an options or config object. A verb the file does not
settle is ``""``, never a GET.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from ..strings import Arg, call_arguments, js_local_value, select_argument, split_top_level
from .client_calls import TS_CAST_RE, method_from_argument
from .dialect import method_from_callee

_BLOCK_COMMENT_RE = re.compile(r"/\*[^*]*\*+(?:[^/*][^*]*\*+)*/")
# A `method` key anywhere in an expression, whose value may be a verb: `on && { method }`.
_NAMES_A_METHOD_RE = re.compile(
    r"""(?<![\w$.])(['"]?)method\1\s*(?:[,}]|:\s*(?!['"`](?!(?:get|post|put|patch|delete|head|options)\b)))"""
    r"""|\[\s*['"`]method['"`]\s*\]\s*:""",
    re.IGNORECASE,
)
#: ``['method']: 'PUT'``, a key written in brackets.
BRACKETED_KEY_RE = re.compile(r"""^\[\s*['"`](\w+)['"`]\s*\]""")
#: The callee names that read as an HTTP wrapper rather than navigation/util.
HTTP_NAME_RE = re.compile(r"(?i)fetch|request|http|api|ajax|rest|rpc")
_NAME_RE = re.compile(r"[A-Za-z_$][\w$]*")
# `apiPost`, `postJson`: in `loadPost` the word is what is read, not how.
_VERB_NAME_RE = re.compile(
    r"\$?(?:(?:api|http|rest|ajax|axios|json|request|send|do)_?)*(?:get|post|put|patch|delete|head)",
    re.IGNORECASE,
)
_TWO_WAY_RE = re.compile(r"(?:[^?]|\?[.?])+\?(?![.?])([^?:]+):([^?:]+)")


def fetch_methods(content: str, start: int) -> list[str | None]:
    """The verbs the options of the ``fetch`` at *start* name, as :func:`options_methods`."""
    args = call_arguments(content, content.index("(", start)) or []
    return options_methods(content, args[1:2], start)


def options_methods(content: str, args: list[str], start: int) -> list[str | None]:
    """The verbs the options argument in *args* names for the call at *start*: ``[None]`` when
    it names none and ``[""]`` when the file does not settle the one it names.

    Options handed on whole (``(init) => fetch("/api/orders", init)``) name none: a GET unless
    a caller says otherwise, as for a wrapper with a route of its own.
    """
    if not args:
        return [None]
    found = _named_method(content, *_held(content, args[0], start))
    return [None] if found is None else verbs_of(content, *found)


def _named_method(content: str, options: str, at: int) -> tuple[str, int] | None:
    """What *options* gives ``method`` and the offset to read it at, the last entry to name it first.
    Spreads are followed; the value is ``""`` when a choice (``on ? { method: 'POST' } : {}``) names it.
    """
    if not options.startswith("{"):
        held = (_held(content, name, at)[0] for name in _NAME_RE.findall(options))
        return ("", at) if any(map(_NAMES_A_METHOD_RE.search, (options, *held))) else None
    for entry in reversed(option_entries([options])):
        entry = BRACKETED_KEY_RE.sub(r"\1", entry.strip())
        if entry.startswith("..."):
            found = _named_method(content, *_held(content, entry[3:], at))
            if found is not None:
                return found
        elif entry.startswith("["):
            return "", at  # `[key]: value` may be the method
        elif (value := option_value([f"{{{entry}}}"], "method")) is not None:
            return value, at
    return None


def _held(content: str, arg: str, start: int) -> tuple[str, int]:
    """*arg*, or the value of the local it names, and the offset its own names are read at."""
    text = TS_CAST_RE.sub("", arg).strip()
    value = js_local_value(content, text, start) if _NAME_RE.fullmatch(text) else None
    if value is None:
        return text, start
    written = re.compile(rf"(?<![\w$]){re.escape(text)}(?![\w$])[^=\n]*=\s*{re.escape(value)}")
    at = [m.start() for m in written.finditer(content, 0, start)]
    return TS_CAST_RE.sub("", value), at[-1] if at else start


def written_options(content: str, args: list[str], start: int) -> list[str]:
    """The options argument *args* holds, a local name (``const init = {...}``) as its value."""
    return [_held(content, a, start)[0] for a in args]


def option_value(options: list[str], key: str) -> str | None:
    """What the options object gives *key*, which is itself for a shorthand (``{ method, body }``)."""
    value = next(iter(select_argument(options, Arg(keys=(key,)))), None)
    if value is None and key in (e.strip() for e in option_entries(options)):
        return key
    return value


def option_entries(options: list[str]) -> list[str]:
    return split_top_level(options[0].strip()[1:-1], ",") if options else []


def verbs_of(content: str, value: str, start: int) -> list[str | None]:
    """The verbs a method entry's *value* gives the call at *start*, ``[""]`` when unsettled."""
    value = TS_CAST_RE.sub("", _BLOCK_COMMENT_RE.sub("", value)).strip()
    if _NAME_RE.fullmatch(value):
        value = js_local_value(content, value, start) or value
    return _written_verbs(value)


def _written_verbs(value: str) -> list[str | None]:
    """The verbs the text of *value* spells, ``[""]`` when it does not."""
    value = TS_CAST_RE.sub("", _BLOCK_COMMENT_RE.sub("", value)).strip()
    if "${" not in value:
        value = value.replace("`", "'")
    both = _TWO_WAY_RE.fullmatch(value)
    verbs = [method_from_argument(v) for v in (both.groups() if both else (value,))]
    return [*dict.fromkeys(verbs)] if all(verbs) else [""]


def verb_of_name(callee: str) -> str | None:
    """The verb a wrapper's name gives its calls (``apiPost``), None when it gives none."""
    return (_VERB_NAME_RE.match(callee) and method_from_callee(callee, "")) or None


def spelled_methods(args: list[str]) -> list[str | None]:
    """The verbs an object of *args* spells for ``method`` itself, not through a local or a spread."""
    for arg in reversed(args):
        written = TS_CAST_RE.sub("", arg).strip()
        value = option_value([written], "method") if written.startswith("{") else None
        if value is not None and (verbs := _written_verbs(value)) != [""]:
            return verbs
    return [None]


_BODY_FIELD_RE = re.compile(r"""(['"`])[^'"`$A-Z]*\1""")
_FUNCTION_RE = re.compile(r"=>|\bfunction\b")


def argument_methods(
    content: str, args: list[str], start: int, callee: str = ""
) -> list[str | None]:
    """:func:`options_methods` for a wrapper whose options may be any of *args*, its arguments
    after the URL, the last one first.

    One of them may be a body with a ``method`` of its own (``{ method: 'card' }``), and a
    callback holds calls of its own: neither names the verb. When *callee* names it itself
    (``apiPost(url, hook)``), only one spelled in the call says otherwise. A ``method`` that is
    not spelled there may be a body's too, so it settles nothing against the verb such a call
    has without it, unless *callee* is an HTTP name with no verb in it (``apiFetch``).
    """
    default = method_from_callee(callee)
    takes_options = HTTP_NAME_RE.search(callee) and not method_from_callee(callee, "")
    if not takes_options:
        spelled = spelled_methods(args)
        if verb_of_name(callee):
            return spelled if len(spelled) == 1 else [None]  # a choice is the body's
        if spelled != [None]:
            return spelled
    found = next((m for m in _options_of(content, args, start) if m != [None]), [None])
    return found if found == [None] or takes_options or found == [default] else [""]


def _options_of(content: str, args: list[str], start: int) -> Iterator[list[str | None]]:
    """What each of *args* names as its method, the last first; callbacks and bodies left out."""
    for arg in reversed(args):
        options, _ = _held(content, arg, start)
        if not options.startswith("{") and _FUNCTION_RE.search(options):
            continue
        value = option_value([options], "method")
        if value and _BODY_FIELD_RE.fullmatch(value) and _written_verbs(value) == [""]:
            continue
        yield options_methods(content, [arg], start)


__all__ = [
    "BRACKETED_KEY_RE",
    "HTTP_NAME_RE",
    "argument_methods",
    "fetch_methods",
    "option_entries",
    "option_value",
    "options_methods",
    "spelled_methods",
    "verb_of_name",
    "verbs_of",
    "written_options",
]
