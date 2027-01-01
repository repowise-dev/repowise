"""Folders a script, a pipeline or a project file enters, copies or runs a tool in.

A front end that ``build.sh`` builds with ``cd web`` has no importer: its users are
the commands that go there. Only a command counts, read from files that hold them.
Being listed as a member of an npm workspace does not: every package of one is.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection, Iterable, Iterator

_PROJECT_SUFFIXES = (".csproj", ".vbproj", ".fsproj", ".props", ".targets")
_COMMAND_SUFFIXES = (
    *(".sh", ".bash", ".ps1", ".psm1", ".cmd", ".bat", ".yml", ".yaml", ".mk"),
    *_PROJECT_SUFFIXES,
)
_COMMAND_FILES = re.compile(
    r"^(?:(?:.+\.)?dockerfile(?:\..+)?|containerfile|jenkinsfile|(?:gnu)?makefile|justfile|package\.json)$",
    re.IGNORECASE,
)
_PATH = r"\\?[\"']?([^\s\"'`;&|(),{}<>]+)"
#: What changes the folder, or names the one a tool works in.
_ENTERS = re.compile(
    r"(?:(?<![\w./$-])(?:cd|pushd|Set-Location|Push-Location)\s+(?:-Path\s+|/d\s+)?"
    r"|(?<![\w-])--(?:prefix|cwd|dir|directory|project-dir|workspace|filter)[=\s]\s*"
    r"|(?<!\S)-C\s+"
    r"|(?<![\w-])working-?directory\s*[:=]\s*"
    r"|^\s*(?:-\s+)?(?:context|build)\s*:\s+)" + _PATH,
    re.IGNORECASE,
)
_COPIES = re.compile(r"^\s*(?:COPY|ADD)\s+(?!.*--from=)(.+)$", re.IGNORECASE)
_NOT_RUN = re.compile(r"^\s*(?:#|//|rem\b|::)|\b(?:echo|Write-Host|Write-Output)\b", re.IGNORECASE)
_EXPRESSION = re.compile(r"\$\{\{.*?\}\}")
#: A variable a path starts with: the folder is read after it.
_LEADING_VARIABLE = re.compile(r"(?:\$\{\w+\}|\$\([\w.]+\)|\$(?:env:)?\w+|%[\w~]+%?)[/\\]")
_XML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)


def holds_commands(path: str) -> bool:
    """Whether the file at *path* is a script, a pipeline or a build file."""
    return path.lower().endswith(_COMMAND_SUFFIXES) or (
        _COMMAND_FILES.match(posixpath.basename(path)) is not None
    )


def entered_folders(texts: Iterable[tuple[str, str]], folders: Collection[str]) -> set[str]:
    """Which top-level *folders* one of *texts*, a ``(path, text)`` outside them, enters.

    Ceiling: a path built from a variable in its middle is not followed.
    """
    return {top for path, text in texts for top in _named(path, text) if top in folders}


def _named(path: str, text: str) -> set[str]:
    """The top-level folders the file at *path* enters, other than its own."""
    if path.lower().endswith(_PROJECT_SUFFIXES):
        text = _XML_COMMENT.sub("", text)
    bases = {"", posixpath.dirname(path)}
    return {
        posixpath.normpath(posixpath.join(base, written)).partition("/")[0]
        for written in _written_folders(text)
        for base in bases
    } - {path.partition("/")[0]}


def _written_folders(text: str) -> Iterator[str]:
    """Each folder a command of *text* goes to, as it is written."""
    for line in text.splitlines():
        line = _LEADING_VARIABLE.sub("", _EXPRESSION.sub("$E", line)).replace("\\", "/")
        for match in _ENTERS.finditer(line):
            if not _NOT_RUN.search(line[: match.start()]):
                yield match.group(1)
        copied = _COPIES.match(line)
        if copied is not None:
            # The last word is where it goes in the image.
            yield from [word for word in copied.group(1).split() if word[:2] != "--"][:-1]
