"""The names a Java, Kotlin or Scala file's header gives it: its package and its file class.

Every function here takes text without comments (``source_mask.drop_jvm_comments``).
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

PACKAGE_RE = re.compile(r"^[^\S\n]*package\s+([\w.]+)", re.MULTILINE)

# Chained Scala package clauses (``package org.example`` then ``package
# tools`` → org.example.tools) are scanned line-wise from the top of the
# file; ``package object foo`` is a definition, not a clause.
_SCALA_PACKAGE_LINE_RE = re.compile(r"package\s+(?!object\b)([\w.]+)")

_STRING = r'"(?:\\.|[^"\\])*"'
# The file annotations a Kotlin file may open with, before its package:
# ``@file:JvmName("Texts")``, or several in ``@file:[..]``.
_KT_FILE_ANNOTATIONS_RE = re.compile(
    rf'\ufeff?(?:\s*@file\s*:\s*(?:\[(?:[^\]"]|{_STRING})*\]'
    rf'|[\w.]+(?:\s*\((?:[^()"]|{_STRING}|\([^()]*\))*\))?))*'
)
_JVM_NAME_RE = re.compile(r'\bJvmName\s*\(\s*(?:name\s*=\s*)?"([^"]+)"')

# Kotlin top-level callables (``fun`` / ``val`` / ``var`` / ``const val``),
# including extension forms. A Kotlin import can name one directly
# (``import com.acme.util.shout``), and the declaring file rarely shares the
# name (``StringUtils.kt``), so a scan for types never sees it.
#
# "Top level" is approximated by column 0: the match is anchored at the start
# of the line with no leading indentation, which excludes members of a class
# body and local declarations. It is a line scan, not a parse, so a column-0
# declaration inside a raw string or an unindented class body is a (rare)
# false positive.
_KT_TOP_LEVEL_CALLABLE_RE = re.compile(
    r"^(?P<mods>(?:(?:@\w+(?:\([^)\n]*\))?|public|internal|private|protected"
    r"|inline|infix|operator|tailrec|suspend|external|expect|actual|const"
    r"|lateinit|override|open|final|abstract)[ \t]+)*)"
    r"(?P<kw>fun|val|var)[ \t]+(?P<rest>[^\n]*)",
    re.MULTILINE,
)
_KT_GENERIC_RE = re.compile(r"<[^<>]*>")
_KT_TRAILING_IDENT_RE = re.compile(r"(\w+)\s*$")
_KT_KEYWORD_ONLY_RE = re.compile(r"^(?:interface)\b")


def _kotlin_callables(text: str) -> tuple[str, ...]:
    """Names of non-private top-level ``fun`` / ``val`` / ``var`` in Kotlin text.

    Extension declarations yield the member name, not the receiver:
    ``fun <T : Any> Mono<T>.captureMetrics(`` -> ``captureMetrics`` and
    ``val String.shout: String`` -> ``shout``. ``private`` declarations are
    file-local and cannot be imported, so they are skipped.
    """
    names: list[str] = []
    for m in _KT_TOP_LEVEL_CALLABLE_RE.finditer(text):
        if re.search(r"\bprivate\b", m.group("mods")):
            continue
        rest = m.group("rest")
        if m.group("kw") == "fun" and _KT_KEYWORD_ONLY_RE.match(rest):
            continue  # ``fun interface Foo`` declares a type, not a function
        # Drop generic argument lists (innermost first) so ``<T : Any>`` and
        # ``Map<String, List<Int>>`` receivers cannot hide the name.
        prev = None
        while prev != rest:
            prev = rest
            rest = _KT_GENERIC_RE.sub("", rest)
        if m.group("kw") == "fun":
            head = rest.split("(", 1)[0]
        else:
            head = re.split(r":|=|\bby\b", rest, maxsplit=1)[0]
        ident = _KT_TRAILING_IDENT_RE.search(head)
        if ident:
            names.append(ident.group(1))
    return tuple(names)


def jvm_package(path: str, text: str) -> str:
    """The package *text* declares, ``""`` for none."""
    if path.endswith(".scala"):
        return _scala_package(text)
    match = PACKAGE_RE.search(text)
    return match.group(1) if match else ""


def _scala_package(text: str) -> str:
    """Join chained Scala package clauses from the top of the file.

    Scanning stops at the first non-package code line so a ``package`` token
    later in the file cannot append junk.
    """
    pkgs: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        # A line a nested comment left over starts with ``*``.
        if not stripped or stripped.startswith("*"):
            continue
        m = _SCALA_PACKAGE_LINE_RE.match(stripped)
        if m is None:
            break
        pkgs.append(m.group(1))
    return ".".join(pkgs)


def kotlin_top_level_names(path: str, text: str) -> tuple[str, ...]:
    """What a Kotlin file's top-level functions and properties let others import.

    Their names, then the class Java calls them through; nothing without any.
    """
    callables = _kotlin_callables(text)
    return (*callables, _kotlin_file_class(path, text)) if callables else ()


def _kotlin_file_class(path: str, text: str) -> str:
    """``UtilKt`` for ``Util.kt`` and ``util.kt``, or the name ``@file:JvmName`` gives."""
    annotations = _KT_FILE_ANNOTATIONS_RE.match(text)
    named = _JVM_NAME_RE.search(annotations.group()) if annotations else None
    if named is not None:
        return named.group(1)
    stem = PurePosixPath(path.replace("\\", "/")).stem
    return f"{stem[:1].upper()}{stem[1:]}Kt"


def jvm_module_name(path: str, text: str) -> str:
    """What a file's header tells other files: ``com.shop``, and ``com.shop.UtilKt`` in Kotlin."""
    package = jvm_package(path, text)
    names = kotlin_top_level_names(path, text) if path.endswith(".kt") else ()
    return f"{package}.{names[-1]}".lstrip(".") if names else package
