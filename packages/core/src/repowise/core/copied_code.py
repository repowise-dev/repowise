"""What a checkout says about code copied into it from another project.

Evidence for the vendored rule in :mod:`repowise.core.code_origin`, which is the
only caller: ask that module where a file comes from, never this one.

A library copied into a first-party tree still names its source, in the README
beside it or in the notices its files keep. A notice means little on its own: a
contributor's, an employer's, the one a fork inherited and the one a file keeps
for a single borrowed function all look alike. So notices count only for a whole
folder on a library shelf, read against whose names the rest of the repository
carries. A lone file with a foreign notice stays production, unless the notice
names the file itself as its holder (:func:`licenses_itself`).
"""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from itertools import islice
from pathlib import PurePosixPath

__all__ = ["comment_text", "in_copied_package", "in_readme_copy", "licenses_itself", "squash"]

# Longest first, so "/*" is stripped whole rather than as "/".
_COMMENT_PREFIXES: tuple[str, ...] = ("<!--", "//", "/*", "--", "#", "*", ";")
_PREAMBLE_PREFIXES = ("package ", "import ", "from ", "using ", "<?php", "@file:")
_HEAD_BYTES = 4096
# A notice fits well inside this; a longer line is data.
_LINE_CHARS = 300


def squash(text: str) -> str:
    """Lowercase alphanumerics only, so ``my-lib`` and ``MyLib`` compare equal."""
    return re.sub(r"[^0-9a-z]", "", text.lower())


def comment_text(line: str) -> str | None:
    """The text of a comment line, None for anything else."""
    for prefix in _COMMENT_PREFIXES:
        if line.startswith(prefix):
            return line[len(prefix) :].strip()
    return None


# --------------------------------------------------------------------------
# The notice at a file's top
# --------------------------------------------------------------------------

# The line must open with the notice: "the above copyright notice" and "THE
# COPYRIGHT HOLDERS" are the license's own words, not a holder.
_YEARS = r"(?:(?:\d{4}|present|now)[\s,\-\u2013]*)*"
_COPYRIGHT_RE = re.compile(
    r"^\W*(?:SPDX-FileCopyrightText:\s*)?(?:portions\s+)?"
    r"(?:copyright\b(?:\s*(?:\(c\)|\u00a9|&copy;))?|\(c\)|\u00a9)[\s:,]*"
    rf"{_YEARS}(?:by\s+)?(?P<holder>[^\W_].*)$",
    re.IGNORECASE,
)
# Where the holder's name ends.
_HOLDER_END_RE = re.compile(
    r"\s*(?:[<(,;|]|https?:|\.(?:\s|$)|\s-\s|\ball rights\b|\b(?:and|&)\s+(?:other|individual|its)\b"
    r"|\band/or\b|\band contributors\b|\binc\b|\bllc\b|\bltd\b|\bcorp\b)",
    re.IGNORECASE,
)
_MENTION_RE = re.compile(r"copyright|\(c\)|\u00a9", re.IGNORECASE)
_NOT_HOLDERS = frozenset({"", "notice", "holder", "holders", "owner", "owners", "and", "in"})
# License texts meant to travel with the code they cover. A GPL or Apache notice
# only points at the license, so any file of the repository may carry one.
_LICENSE_TEXTS = (
    "permission is hereby granted, free of charge",
    "redistribution and use in source and binary forms",
    "permission to use, copy, modify",
    "this software is provided 'as-is'",
)
# "Dual licensed under the MIT license or GPLv3": a grant on a library's own file.
# Each license is paired with words its text has and a repository's license file
# under another license does not.
_GRANT_RE = re.compile(
    r"\blicen[cs]ed under (?:the |an? )?(mit|apache|bsd|gnu|gpl|lgpl|mpl|mozilla)\b"
)
_GRANT_TEXTS = {
    "mit": "permissionisherebygranted",
    "apache": "apachelicense",
    "bsd": "redistributionanduseinsource",
    "gnu": "gnu",
    "gpl": "gnu",
    "lgpl": "gnu",
    "mpl": "mozillapublic",
    "mozilla": "mozillapublic",
}


@dataclass(frozen=True)
class _Notice:
    holders: frozenset[str]
    has_license_text: bool
    grant: str | None


_NO_NOTICE = _Notice(frozenset(), False, None)


def _leading_comments(head: str) -> Iterator[str]:
    """The comment lines above a file's first line of code."""
    in_block = False
    for raw in head.lstrip("\ufeff").splitlines():
        line = " ".join(raw[:_LINE_CHARS].split())
        if not line:
            continue
        text = line if in_block else comment_text(line)
        if text is None:
            if not line.startswith(_PREAMBLE_PREFIXES):
                return
            continue
        yield text
        in_block = (in_block or line.startswith("/*")) and "*/" not in line


def _holder_names(lines: list[str]) -> set[str]:
    matches = filter(None, map(_COPYRIGHT_RE.match, lines))
    return {_HOLDER_END_RE.split(m.group("holder"), maxsplit=1)[0].strip(" .*/") for m in matches}


@lru_cache(maxsize=256)
def _notice(head: str) -> _Notice:
    if not _MENTION_RE.search(head):
        return _NO_NOTICE
    lines = list(_leading_comments(head))
    names = _holder_names(lines)
    words = " ".join(" ".join(line.strip("* ") for line in lines).lower().split())
    grant = _GRANT_RE.search(words)
    return _Notice(
        frozenset(map(squash, names)) - _NOT_HOLDERS,
        any(phrase in words for phrase in _LICENSE_TEXTS),
        grant.group(1) if grant else None,
    )


def licenses_itself(stem: str, head: str) -> bool:
    """Whether the file's notice names the file as its copyright holder and carries
    a license text (``Copyright (c) 2017 TGASharpLib`` over the MIT text in
    ``TGASharpLib.cs``): a single-file library that keeps its own license. A
    repository's own notice names a person or an organisation, not each file, and
    a file that names another holder beside itself is not only its own."""
    notice = _notice(head)
    return notice.has_license_text and notice.holders == {squash(stem)}


# --------------------------------------------------------------------------
# Whose repository it is
# --------------------------------------------------------------------------

# Enough files to see every holder that owns a share of the repository, spread
# evenly over it, without reading a large tree twice.
_SURVEY_FILES = 4000
# Folders a repository keeps several libraries in. A singular ``lib/`` or
# ``library/`` is as often the one the repository publishes. A monorepo keeps its
# own packages in ``libs/`` too, so the library's folder has to carry someone
# else's notices, and where most of the code is on a shelf the name says nothing.
_SHELVES = frozenset({"libs", "libraries", "external", "externals", "extern", "contrib"})
_SHELVED_SHARE = 0.5
# A holder on more than this share of the files off the shelves writes here too.
_OFF_SHELF_SHARE = 0.01
# A shorter repository or owner name is inside too many other names to mean anything.
_MIN_NAME = 3
_LICENSE_NAMES = ("license", "licence", "copying", "copyright", "unlicense", "authors")


@dataclass(frozen=True)
class _Survey:
    own: frozenset[str]
    has_shelves: bool
    license_files: str
    names: frozenset[str]

    def owns(self, holder: str) -> bool:
        return (
            holder in self.own
            or holder in self.license_files
            or any(name in holder for name in self.names)
        )

    def licensed_apart(self, notice: _Notice) -> bool:
        """Whether the notice licenses its own file: it carries a license text, or
        grants a license the repository's is not."""
        if notice.has_license_text:
            return True
        return bool(notice.grant) and _GRANT_TEXTS[notice.grant] not in self.license_files


def read_head(path: str, limit: int = _HEAD_BYTES) -> str:
    """The first *limit* bytes of *path* as text, ``""`` when it is not a readable file."""
    try:
        if not os.path.isfile(path):
            return ""
        with open(path, "rb") as fh:
            return fh.read(limit).decode("utf-8", errors="ignore")
    except (OSError, ValueError):
        return ""


# Ceiling: memoised per root for the process, like the docs-site check, so a
# long-running process keeps its first answer until it restarts.
@lru_cache(maxsize=64)
def _survey(root: str, suffixes: tuple[str, ...]) -> _Survey:
    from .fs_walk import INDEX_BLOCKED_DIRS, walk_repo
    from .git_refs import remote_name, remote_owner

    files = sorted(
        os.path.join(folder, name)
        for folder, _subdirs, names in walk_repo(root, prune_dirs=INDEX_BLOCKED_DIRS)
        for name in names
        if name.lower().endswith(suffixes)
    )
    sample = files[:: len(files) // _SURVEY_FILES + 1]
    off_shelf = [
        path
        for path in sample
        if _shelf_index(os.path.relpath(path, root).replace(os.sep, "/").split("/")[:-1]) is None
    ]
    holders: Counter[str] = Counter()
    for path in off_shelf:
        holders.update(_notice(read_head(path)).holders)
    return _Survey(
        frozenset(h for h, n in holders.items() if n > len(off_shelf) * _OFF_SHELF_SHARE),
        len(off_shelf) > len(sample) * _SHELVED_SHARE,
        _license_files(root),
        frozenset(
            name
            for text in (os.path.basename(root), remote_name(root), remote_owner(root))
            if len(name := squash(text)) >= _MIN_NAME
        ),
    )


def _shelf_index(folders: list[str]) -> int | None:
    return next((i for i, name in enumerate(folders) if name.lower() in _SHELVES), None)


def _license_files(root: str) -> str:
    try:
        names = os.listdir(root)
    except OSError:
        return ""
    return squash(
        " ".join(
            read_head(os.path.join(root, n))
            for n in sorted(names)
            if n.lower().startswith(_LICENSE_NAMES)
        )
    )


def _foreign(notice: _Notice, survey: _Survey) -> bool:
    """Whether the notice names holders and none of them is the repository's."""
    return bool(notice.holders) and not any(map(survey.owns, notice.holders))


# --------------------------------------------------------------------------
# A library's folder on a shelf
# --------------------------------------------------------------------------

# A larger folder is not judged: what a sample of it shows can miss the half the
# repository wrote.
_PACKAGE_FILES = 200
# A file with no notice counts as part of the copy only beside enough files that
# have one: a team adds its own helpers next to two copied classes.
_NOTICED_SHARE = 2 / 3


def in_copied_package(normalized: str, root: str, suffixes: tuple[str, ...]) -> bool:
    """Whether a folder between a library shelf and the file is a copied library."""
    parts = normalized.split("/")[:-1]
    shelf = _shelf_index(parts)
    return shelf is not None and any(
        _is_copied_package(os.path.join(root, *parts[: i + 1]), root, suffixes)
        for i in range(shelf + 1, len(parts))
    )


def _source_files(folder: str, suffixes: tuple[str, ...]) -> Iterator[str]:
    from .fs_walk import walk_repo

    for here, subdirs, names in walk_repo(folder):
        subdirs.sort()
        for name in sorted(names):
            if name.lower().endswith(suffixes):
                yield os.path.join(here, name)


@lru_cache(maxsize=4096)
def _is_copied_package(folder: str, root: str, suffixes: tuple[str, ...]) -> bool:
    """Whether the notices in *folder* cover most of it, none is the repository's,
    and one puts the code under a license of its own.

    The license is what a colleague's bare "Copyright 2024 Jane" lacks.
    """
    survey = _survey(root, suffixes)
    if not survey.has_shelves:
        return False
    files = list(islice(_source_files(folder, suffixes), _PACKAGE_FILES + 1))
    if len(files) > _PACKAGE_FILES:
        return False
    notices = [n for n in map(_notice, map(read_head, files)) if n.holders]
    return (
        bool(notices)
        and len(notices) >= len(files) * _NOTICED_SHARE
        and all(_foreign(n, survey) for n in notices)
        and any(map(survey.licensed_apart, notices))
    )


# --------------------------------------------------------------------------
# A README that says the folder is a copy
# --------------------------------------------------------------------------

_README_RE = re.compile(r"^readme(?:\.(?:md|markdown|adoc|rst|txt))?$", re.IGNORECASE)
_README_LINES = 15
# The sentence has to be about the folder's code: "This is a copy of", "This source
# was taken from", "These header files are vendored from". One about its defaults
# or its values says nothing. A sentence with no subject needs a link to the source.
# The words between are the ones that qualify a copy: "was built from a fork of" and
# "is not a copy of" describe code of the repository's own.
_COPY_QUALIFIERS = (
    r"(?:a|an|the|our|originally|directly|mostly|largely|slightly|lightly|modified|patched|adapted"
    r"|local|partial|minimal|temporary|trimmed(?:-down)?|stripped(?:-down)?|verbatim|exact)"
)
_COPY_SENTENCE_RE = re.compile(
    r"^\W*(?:"
    r"(?:this|these|the)\s+(?:(?:[\w`'.\-]+\s+){0,2}?"
    r"(?:code|sources?|folder|directory|module|package|library|project|classes|files|headers)\s+)?"
    r"(?:is|are|was|were|has been|have been)\s+(?:" + _COPY_QUALIFIERS + r"\s+){0,4}"
    r"(?:(?:copy|copies|fork|(?:vendored|forked|shaded) (?:copy|version))\s+of\b"
    r"|(?:forked|copied|vendored|taken|imported)\s+(?:\w+\s+)?from\b)"
    r"|(?:forked|copied|vendored)\s+from\b.*https?://)",
    re.IGNORECASE,
)


# What follows "copied from": a path or a file name, perhaps quoted, as a link or in
# code marks.
_SOURCE_PATH_RE = re.compile(r"[\s:`'\"(\[]*(?!https?:)([\w@.\-]*[/.][\w@./\-]*)")


def in_readme_copy(normalized: str, root: str) -> bool:
    """Whether a README above the file, below the root, says its folder is a copy."""
    parts = PurePosixPath(normalized).parts[:-1]
    return any(
        _readme_says_copy(os.path.join(root, *parts[: i + 1]), root) for i in range(len(parts))
    )


@lru_cache(maxsize=16384)
def _readme_says_copy(folder: str, root: str) -> bool:
    try:
        names = [n for n in os.listdir(folder) if _README_RE.match(n)]
    except (OSError, ValueError):
        return False
    for name in names:
        text = read_head(os.path.join(folder, name))
        lines = [" ".join(x[:_LINE_CHARS].split()) for x in text.splitlines() if x.strip()]
        if any(_says_copied(line, folder, root) for line in lines[:_README_LINES]):
            return True
    return False


def _says_copied(line: str, folder: str, root: str) -> bool:
    """Whether the sentence names a copy, and not of a folder in this repository."""
    match = _COPY_SENTENCE_RE.match(line)
    if match is None:
        return False
    source = _SOURCE_PATH_RE.match(line[match.end() :])
    return source is None or not any(
        os.path.exists(os.path.join(base, source.group(1).rstrip("."))) for base in (folder, root)
    )
