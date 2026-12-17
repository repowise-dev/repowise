"""Normalization for declared return types used by chained-call resolution."""

from __future__ import annotations

import re

from .models import TS_JS_LANGUAGES
from .type_names import bare_type_name, written_type_key

_NULLISH_UNION = re.compile(r"\s*\|\s*(?:null|undefined)\b")
_CPP_PREFIX = re.compile(r"^(?:(?:const|volatile|typename|class|struct)\s+)+")
_CPP_SUFFIX = re.compile(r"\s*(?:\*|&|&&)\s*$")


def declared_return_type(signature: str) -> str | None:
    """Return the declared portion of a stored symbol signature, if present.

    The arrow is the one after the first parameter list, so a function-typed
    parameter (``f(cb: () -> Foo) -> Bar``) does not end the list early.
    """

    scan_from = _after_type_parameters(signature)
    opened = signature.find("(", scan_from)
    # With no parameter list (a Dart getter, ``names -> List<String>``), the
    # ``<...>`` that was skipped is the return type's own, so look from the start.
    arrow = signature.find(" -> ", scan_from if opened >= 0 else 0)
    if 0 <= opened < arrow:
        depth = 0
        for index in range(opened, len(signature)):
            depth += {"(": 1, ")": -1}.get(signature[index], 0)
            if depth == 0:
                arrow = signature.find(" -> ", index)
                break
    value = signature[arrow + 4 :].strip() if arrow >= 0 else ""
    return value or None


_TYPE_PARAMETER_CLOSERS = {"<": ">", "[": "]"}


def _after_type_parameters(signature: str, start: int = 0) -> int:
    """The index past a type-parameter list that sits before the parameter list.

    Go writes type parameters as ``[Q any]``, TypeScript and Rust as ``<T>``,
    right after the callable name. A bound inside them can hold parentheses or
    an arrow (``fn apply<F: Fn(i32) -> i32>(f: F, x: i32)``), so the readers
    of the parameter list start here instead of at the first ``(``. Returns
    *start* when the parameter list, a Go receiver, or ``operator()`` comes
    first. Nested ``<>`` and ``[]`` are balanced, and the ``>`` of ``->`` and
    ``=>`` closes no ``<``.
    """
    index = start
    while index < len(signature):
        char = signature[index]
        if char == "(":
            return start
        if char in _TYPE_PARAMETER_CLOSERS:
            end = _matching_closer(signature, index)
            return start if end is None else end + 1
        index += 1
    return start


def _matching_closer(signature: str, opened: int) -> int | None:
    """The index of the bracket that closes the ``<`` or ``[`` at *opened*."""
    closer = _TYPE_PARAMETER_CLOSERS[signature[opened]]
    depth = 0
    previous = ""
    for index in range(opened, len(signature)):
        char = signature[index]
        arrow = char == ">" and previous in ("-", "=")
        previous = char
        if char == signature[opened]:
            depth += 1
        elif char == closer and not arrow:
            depth -= 1
            if depth == 0:
                return index
    return None


_PAIRS = {"(": ")", "[": "]", "{": "}", "<": ">"}


def signature_parameters(signature: str) -> list[str] | None:
    """The top-level parameter texts of a stored callable signature.

    ``[]`` for an empty list, None when the signature has no closed list. A
    C/C++ ``(void)`` list is empty, ``operator()(int)`` lists ``int``, and a
    trailing comma (Kotlin, Swift, Dart, TypeScript) closes no parameter.
    """
    operator = signature.find("operator()")
    search_from = 0 if operator < 0 else operator + len("operator()")
    start = signature.find("(", _after_type_parameters(signature, search_from))
    if start < 0:
        return None
    pieces: list[str] = []
    current: list[str] = []
    content = False
    closers: list[str] = []
    previous = ""
    for char in signature[start + 1 :]:
        # The ``>`` of ``->`` and of ``=>`` is an arrow, and closes no ``<``.
        arrow = char == ">" and previous in ("-", "=")
        previous = char
        if char == ")" and not closers:
            if not pieces or "".join(current).strip():
                pieces.append("".join(current))
            return pieces if content and [p.strip() for p in pieces] != ["void"] else []
        if char in _PAIRS:
            closers.append(_PAIRS[char])
        elif closers and char == closers[-1] and not arrow:
            closers.pop()
        elif char == "," and not closers:
            pieces.append("".join(current))
            current = []
            continue
        elif not char.isspace() and not closers:
            content = True
        current.append(char)
    return None


def signature_parameter_count(signature: str) -> int | None:
    """Count top-level parameters in a stored callable signature."""
    parameters = signature_parameters(signature)
    return None if parameters is None else len(parameters)


def signature_parameter_range(signature: str, language: str) -> tuple[int, int | None] | None:
    """``(fewest, most)`` arguments a call may pass; ``most`` is None when open.

    Java ``T...``, C# ``params``, C ``...``, Kotlin ``vararg`` and a C++
    parameter pack leave the top open, a C#, C++ or Kotlin default lowers the
    floor, and a C# extension method is also called on its receiver, one
    argument short of its declared list.
    """
    parameters = signature_parameters(signature)
    if parameters is None:
        return None
    texts = [text.strip() for text in parameters]
    fewest = most = len(texts)
    if not texts:
        return 0, 0
    if language in ("java", "cpp") and "..." in texts[-1]:
        fewest, most = fewest - 1, None
    if language == "kotlin" and any("vararg" in text.split() for text in texts):
        fewest, most = fewest - 1, None
    if language in ("csharp", "cpp", "kotlin"):
        fewest -= sum(1 for text in texts if "=" in text)
    if language == "csharp":
        if texts[-1].startswith("params "):
            fewest, most = fewest - 1, None
        if texts[0].startswith("this "):
            fewest -= 1
    return max(fewest, 0), most


def go_first_result(value: str) -> str:
    """The first result's type of a go result list, ``(*T, error)`` -> ``*T``.

    Named results group their names, so ``(a, b *T, err error)`` types ``a``
    by the first entry that carries a type.
    """
    if not value.startswith("(") or not value.endswith(")"):
        return value
    entries: list[str] = []
    depth = 0
    current = ""
    for char in value[1:-1]:
        if char == "," and depth == 0:
            entries.append(current.strip())
            current = ""
            continue
        depth += (char in "([{") - (char in ")]}")
        current += char
    entries.append(current.strip())
    if not any(" " in entry for entry in entries):
        return entries[0]
    typed = next(entry for entry in entries if " " in entry)
    return typed.split(None, 1)[1]


def normalize_return_type(raw: str, language: str) -> str | None:
    """Reduce a named return type to the repository's class-name key.

    Generic arguments are intentionally not unwrapped: ``future<T>.get()`` is
    a method on ``future``, not on ``T``. Language-specific punctuation is
    removed here, at the boundary where signatures enter resolution. A C#
    generic keeps its arity, ``IFoo`1``, as a declared receiver type does.
    """

    value = raw.strip()
    if language in TS_JS_LANGUAGES:
        value = _NULLISH_UNION.sub("", value).strip()
    if language == "csharp":
        value = value.removeprefix("global::").rstrip("?").strip()
    if language == "java":
        value = value.rstrip("?").strip()
    if language == "go":
        value = value.lstrip("*").strip()
    if language == "cpp":
        value = _CPP_PREFIX.sub("", value)
        while _CPP_SUFFIX.search(value):
            value = _CPP_SUFFIX.sub("", value)

    name = bare_type_name(value).strip()
    if not name.isidentifier():
        return None
    return written_type_key(name, value, language)
