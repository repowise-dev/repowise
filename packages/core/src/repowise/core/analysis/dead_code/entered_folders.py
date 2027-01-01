"""Folders a script, a pipeline or a project file enters, copies or runs a tool in.

A front end that ``build.sh`` builds with ``cd web`` has no importer: its users are
the commands that go there. Only a command counts, read from files that hold them.
Being listed as a member of an npm workspace does not: every package of one is.
"""

from __future__ import annotations

import json
import posixpath
import re
from bisect import bisect_right
from collections.abc import Collection, Iterable, Iterator

from ...config_text import load_json

_PROJECT_SUFFIXES = (".csproj", ".vbproj", ".fsproj", ".props", ".targets")
_COMMAND_SUFFIXES = (
    *(".sh", ".bash", ".ps1", ".psm1", ".cmd", ".bat", ".yml", ".yaml", ".mk"),
    *_PROJECT_SUFFIXES,
)
_COMMAND_FILES = re.compile(
    r"^(?:(?:.+\.)?dockerfile(?:\..+)?|containerfile|jenkinsfile|(?:gnu)?makefile|justfile|package\.json)$",
    re.IGNORECASE,
)
_PATH = r"""(?:"([^"]+)"|'([^']+)'|([^\s"'`;&|(),{}<>]+))"""
#: What changes the folder, or names the one a tool works in.
_ENTERS = re.compile(
    r"(?:(?<![\w./$-])(?:cd|pushd|Set-Location|Push-Location)\s+(?:(?:-\w*|--|/d)\s+)*"
    r"|(?<![\w-])--(?:prefix|cwd|dir|directory|project-dir)[=\s]\s*"
    r"|(?<!\S)(?-i:-C)\s+"
    r"|(?<![\w-])working-?directory\s*[:=]\s*)" + _PATH,
    re.IGNORECASE,
)
#: A package manager picks a workspace package by its folder. ``dotnet test --filter`` picks tests.
_PICKS = re.compile(r"(?<=\s)--(?:workspace|filter)[=\s]\s*" + _PATH)
#: What ends a command, what only prints (with its quoted text), up to where a manager starts
#: another tool, and the package managers.
_PARTS = re.compile(
    r"""([;&|])|(?i:\b(echo|Write-Host|Write-Output)\b(?:\s+(?:"[^"]*"|'[^']*'))?)"""
    r"|(\b(?:exec|dlx)\s+(?:-[^\s;&|]+(?:\s+|$|(?=[;&|])))*+)"
    r"|\b(?:p?npm|yarn|bun|turbo|lerna)\b"
)
_SPACE = re.compile(r"\s*")
#: The folder an image is built from, in a compose file or a GitHub workflow.
_IMAGE_FILES = re.compile(r"(?:^|/)(?:docker-)?compose[^/]*\.ya?ml$|^\.github/", re.IGNORECASE)
_IMAGE_FOLDER = re.compile(r"^\s*(?:-\s+)?(?:context|build)\s*:\s+" + _PATH)
_COPIES = re.compile(r"^[ \t]*(?:COPY|ADD)[ \t]+(?=\S)(?!.*--from=)(.+)$", re.IGNORECASE | re.MULTILINE)
_DOCKERFILE = re.compile(r"(?:^|/)(?:[^/]+\.)?(?:dockerfile|containerfile)(?:\.[^/]+)?$", re.IGNORECASE)
_WORD = re.compile(r""""([^"]+)"|'([^']+)'|(\S+)""")
#: A comment, or a text of a YAML file that only describes.
_NO_COMMAND = re.compile(
    r"(?:^|\s)#|^\s*(?://|rem\b|::|(?:-\s+)?[\"']?(?:name|displayName|title|description|summary)[\"']?\s*:)",
    re.IGNORECASE,
)
_EXPRESSION = re.compile(r"\$\{\{(?:(?!\$\{\{|\}\}).)*\}\}")
#: A variable a path starts with: the folder is read after it.
_VARIABLE = r"(?:\$\{\w+\}|\$\([\w.]+\)|\$(?:env:)?\w+|%[\w~]+%?)"
_LEADING_VARIABLE = re.compile(rf"(?:\"{_VARIABLE}\"|{_VARIABLE})[/\\]")
_XML_COMMENT = re.compile(r"<!--(?:(?!<!--|-->).)*-->", re.DOTALL)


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
    folder = posixpath.dirname(path)
    # A script may be started from the root or from its own folder.
    bases = {"", folder}
    if path.lower().endswith(_PROJECT_SUFFIXES):
        text, bases = _XML_COMMENT.sub("", text), {folder}
    elif posixpath.basename(path) == "package.json":
        text, bases = _package_scripts(path, text), {folder}
    written_folders = {*_written_folders(text, _IMAGE_FILES.search(path) is not None)}
    if _DOCKERFILE.search(path) is not None:
        written_folders.update(_copied_folders(text))
    return {
        posixpath.normpath(posixpath.join(base, written)).partition("/")[0]
        for written in written_folders
        for base in bases
    } - {path.partition("/")[0]}


def _package_scripts(path: str, text: str) -> str:
    """The commands of a ``package.json``, one on each line."""
    try:
        manifest = load_json(text, path)
    except json.JSONDecodeError:
        return ""
    scripts = manifest.get("scripts") if isinstance(manifest, dict) else None
    if not isinstance(scripts, dict):
        return ""
    return "\n".join(command for command in scripts.values() if isinstance(command, str))


def _written_folders(text: str, image: bool) -> Iterator[str]:
    """Each folder a command of *text* goes to, as it is written. *image*: the file also
    names the folders its images are built from."""
    for line in text.splitlines():
        line = _LEADING_VARIABLE.sub("", _EXPRESSION.sub("$E", line)).replace("\\", "/")
        yield from _command_folders(line)
        built = _IMAGE_FOLDER.match(line) if image else None
        if built is not None:
            yield _unquoted(built)


def _command_folders(line: str) -> Iterator[str]:
    """Each folder a command of *line* enters or picks. In one pass: a minified file is one line."""
    comment = _NO_COMMAND.search(line)
    end = comment.end() if comment is not None else len(line) + 1
    states = _CommandStates(line)
    for match in (*_entering(line, states), *_picking(line, states)):
        if match.start() < end:
            yield _unquoted(match)


class _CommandStates:
    """Where the commands of a line only print, and where a package manager reads the flags."""

    def __init__(self, line: str) -> None:
        self._starts, self._states = [0], [(False, 0)]
        for part in _PARTS.finditer(line):
            ends, printer, runs = part.groups()
            prints, manager = (False, 0) if ends else self._states[-1]
            if runs:
                manager = 0
            elif not (ends or printer or prints):
                manager = part.end()
            # The text a command prints is part of it; the flags before a tool are the manager's.
            self._starts.append(part.start() if printer else part.end())
            self._states.append((prints or bool(printer), manager))

    def at(self, position: int) -> tuple[bool, int]:
        """Whether the command at *position* prints, and where its package manager ends (or 0)."""
        return self._states[bisect_right(self._starts, position) - 1]


def _entering(line: str, states: _CommandStates) -> Iterator[re.Match[str]]:
    for match in _ENTERS.finditer(line):
        prints, _ = states.at(match.start())
        if not prints:
            yield match


def _picking(line: str, states: _CommandStates) -> Iterator[re.Match[str]]:
    picked = after = 0
    for match in _PICKS.finditer(line):
        _, manager = states.at(match.start())
        # A later ``--filter`` may be for the tool that the manager runs.
        if manager and (manager > picked or match.start() == after):
            picked, after = match.end(), _SPACE.match(line, match.end()).end()
            yield match


def _copied_folders(text: str) -> Iterator[str]:
    """Each path the Dockerfile *text* copies into its image."""
    for copied in _COPIES.finditer(text):
        # The last word is where it goes in the image.
        yield from _copied(copied.group(1))[:-1]


def _unquoted(match: re.Match[str]) -> str:
    return next(group for group in match.groups() if group)


def _copied(arguments: str) -> list[str]:
    """The words of a Dockerfile's ``COPY``, in its plain or its JSON form."""
    words = [_unquoted(match) for match in _WORD.finditer(arguments)]
    words = [word for word in words if not word.startswith("--")]
    if words and words[0].startswith("["):
        return re.findall(r'"([^"]+)"', arguments)
    return words
