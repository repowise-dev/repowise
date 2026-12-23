"""The names a Java, Kotlin or Scala file's header gives it: its package and its file class.

Every function here takes text without comments (``source_mask.drop_jvm_comments``).
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath

PACKAGE_RE = re.compile(r"^\s*package\s+([\w.]+)", re.MULTILINE)

# Chained Scala package clauses (``package org.example`` then ``package
# tools`` → org.example.tools) are scanned line-wise from the top of the
# file; ``package object foo`` is a definition, not a clause.
_SCALA_PACKAGE_LINE_RE = re.compile(r"package\s+(?!object\b)([\w.]+)")

# ``@file:JvmName("Texts")``, alone or in ``@file:[..]``.
_JVM_NAME_RE = re.compile(
    r"^\s*@file\s*:[^\n\"]*?\bJvmName\s*\(\s*(?:name\s*=\s*)?\"([^\"]+)\"", re.MULTILINE
)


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


def kotlin_file_class(path: str, text: str) -> str:
    """The class Java calls a Kotlin file's top-level functions through.

    ``UtilKt`` for ``Util.kt`` and ``util.kt``, or the name ``@file:JvmName`` gives.
    """
    named = _JVM_NAME_RE.search(text)
    if named is not None:
        return named.group(1)
    stem = PurePosixPath(path.replace("\\", "/")).stem
    return f"{stem[:1].upper()}{stem[1:]}Kt"


def jvm_module_name(path: str, text: str) -> str:
    """What a file's header tells other files: ``com.shop``, and ``com.shop.UtilKt`` in Kotlin."""
    package = jvm_package(path, text)
    if not path.endswith(".kt"):
        return package
    return f"{package}.{kotlin_file_class(path, text)}".lstrip(".")
