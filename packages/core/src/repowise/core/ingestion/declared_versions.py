"""A runtime or framework version a build file declares, with the file and line that declare it.

The manifest readers (``maven_model``, ``msbuild``, ``jvm_gradle``, the npm
and pypi dependency readers) return these, and build units carry them. A
version is stored as the file writes it (``1.8``, ``v4.7.2``, ``>=3.8``):
ordering and end-of-life lookups read it later and never change it here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class DeclaredVersion:
    """``id`` declared at ``version`` in repo-relative ``file`` at 1-based ``line``.

    ``id`` is a runtime (``java``, ``dotnet``, ``dotnet-framework``,
    ``python``, ``node``), a framework (``spring-boot``,
    ``spring-framework``) or the .NET SDK pin (``dotnet-sdk``). ``via`` says
    how the value was reached when the file does not hold it literally: a
    property only an external parent POM defines reads
    ``external parent org.springframework.boot:spring-boot-starter-parent:2.7.18``
    with ``version`` left as written (``${java.version}``).
    """

    id: str
    version: str
    file: str
    line: int
    via: str = ""


# A ``[table]`` or ``[[array.of.tables]]`` header.
_TOML_TABLE_RE = re.compile(r"^\s*\[\[?\s*([^\[\]]+?)\s*\]\]?\s*(?:#.*)?$")


def toml_key_line(text: str, table: str, key: str) -> int:
    """The 1-based line of *key* directly in TOML *table* (dotted, ``tool.poetry.dependencies``), else 0.

    A key written quoted (``"requires-python"``) matches too. Ceiling: a
    key set through a dotted key or an inline table of an outer table is
    not found, and the caller records line 0.
    """
    current = ""
    key_re = re.compile(rf"""^\s*(?:{re.escape(key)}|"{re.escape(key)}"|'{re.escape(key)}')\s*=""")
    for number, line in enumerate(text.splitlines(), 1):
        if header := _TOML_TABLE_RE.match(line):
            current = re.sub(r"\s*\.\s*", ".", header.group(1)).replace('"', "")
        elif current == table and key_re.match(line):
            return number
    return 0


def json_key_line(text: str, parent: str, key: str) -> int:
    """The 1-based line of the first ``"key":`` after the first ``"parent":`` in JSON *text*, else 0."""
    start = re.search(rf'"{re.escape(parent)}"\s*:', text)
    if start is None:
        return 0
    found = re.compile(rf'"{re.escape(key)}"\s*:').search(text, start.end())
    return text.count("\n", 0, found.start()) + 1 if found else 0


__all__ = ["DeclaredVersion", "json_key_line", "toml_key_line"]
