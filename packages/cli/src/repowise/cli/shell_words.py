"""What a shell hands a program for one word of a command, or that it is unsure.

The rewrite hook judges a command by the arguments the program should receive
(``rewrite_hook.auto_approvable``). A shell does
more than split words: it runs ``$(...)``, fills in variables, and turns braces
and globs into other words, paths and flags included. Two allowlists decide
here, one per dialect. A word they do not describe has no known value, and the
caller asks instead of approving.

Stdlib only: this is on the hook's hot path.
"""

from __future__ import annotations

import errno
import fnmatch
import itertools
import os
import re
import stat
from collections.abc import Iterator

#: Characters that mean something to a shell only when nothing quotes them. A
#: quoted one is carried as a private-use character until the word is expanded.
_SPECIAL = "*?[]{},~=:"
_HIDE = {ord(char): 0xE000 + ord(char) for char in _SPECIAL}
_HIDE_BRACES = {code: _HIDE[code] for code in map(ord, "{}")}
_SHOW = {hidden: char for char, hidden in _HIDE.items()}
_PRIVATE_RE = re.compile("[\ue000-\uf8ff]")

#: One piece of a Bash word: a quoted run, an escaped character, or plain text.
#: A ``$`` or a backtick is in none of them, except a ``$`` in double quotes
#: that nothing follows which could name a variable (the end of a regex).
_BASH_PIECE_RE = re.compile(
    r"""'(?P<single>[^']*)'"""
    r'''|"(?P<double>(?:[^"\\$`]|\\.|\$(?=["|) \\]))*)"'''
    r"""|\\(?P<escaped>[^\r\n])"""
    r"""|(?P<plain>[\w./:=,@%+~^*?\[\]{}!#-]|[^\x00-\x7f])""",
    re.DOTALL,
)
_BASH_ESCAPE_RE = re.compile(r"\\([\\\"$`])")

#: One PowerShell argument: a bare word, or a quoted run that may follow one
#: (``--format='%h %s'``). Left out because PowerShell acts on them: ``$``, a
#: backtick, ``( ) { }``, a comma, ``;|&<>``, ``@`` and ``#`` at the start, a
#: ``-x.y`` it splits in two, and the curly quotes it reads as straight ones. A
#: quoted run holds no other quote and ends in no backslash, as Windows PowerShell passes both on unescaped.
_PS_CURLY = "\u2018\u2019\u201a\u201b\u201c\u201d\u201e"
_PS_QUOTED = (
    rf"'(?P<single>[^'\"{_PS_CURLY}\r\n]*(?<!\\))'"
    rf"|\"(?P<double>[^\"$`{_PS_CURLY}\r\n]*(?<!\\))\""
)
_PS_WORD_RE = re.compile(
    rf"(?P<bare>(?![@#]|--%|-\w+\.)[\w./\\:=@%+~^*?\[\]!#-]*)(?:{_PS_QUOTED})?(?=[ \t]|$)"
)

_BRACES_RE = re.compile(r"\{([^{}]*)\}")
_BRACKETS_RE = re.compile(r"\[[\^!]?\]?(?:\[:\w+:\]|[^\]])*\]")
_MAX_BRACE_WORDS = 64
#: Folder entries read to see what a glob matches before giving up.
_MAX_GLOB_ENTRIES = 5_000
#: ``stat.IO_REPARSE_TAG_MOUNT_POINT``, which only Windows defines.
_JUNCTION_TAG = 0xA0000003


def powershell_words(command: str) -> list[str] | None:
    """The arguments of one simple PowerShell command, or None when unsure."""
    words, at, command = [], 0, command.strip()
    while at < len(command):
        match = _PS_WORD_RE.match(command, at)
        if match is None or match.end() == at:
            return None
        words.append(match["bare"] + (match["single"] or match["double"] or ""))
        at = match.end()
        while at < len(command) and command[at] in " \t":
            at += 1
    return words


def runs_code(word: str) -> bool:
    """Whether a Bash *word* may run a command of its own: ``"$(x)"``, a backtick, ``${x@P}``."""
    rest = re.sub(r"\\.|'[^']*'", "", word) if '"' not in word else re.sub(r"\\.", "", word)
    return "`" in rest or "$(" in rest or "${" in rest or "$[" in rest


def bash_word(word: str) -> str | None:
    """*word* without its quotes, quoted specials hidden, or None when unsure.

    *word* is one ``arg`` token of :func:`repowise.cli.shell_lexer.tokenize`.
    """
    if _PRIVATE_RE.search(word) or word.startswith("#"):
        return None
    pieces, at = [], 0
    while at < len(word):
        match = _BASH_PIECE_RE.match(word, at)
        if match is None:
            return None
        text = match[match.lastgroup or 0]
        if match.lastgroup == "double":
            text = _BASH_ESCAPE_RE.sub(r"\1", text)
        pieces.append(text if match.lastgroup == "plain" else text.translate(_HIDE))
        at = match.end()
    return "".join(pieces)


def expand(word: str, base: str) -> list[str] | None:
    """Every word *word* can turn into, or None when unsure.

    *word* comes from :func:`bash_word` or :func:`powershell_words`. A glob
    stays in the result as written, after a look at what it matches from *base*
    (empty: unknown): a name that starts with ``-`` would be a flag, and a link
    can lead anywhere, so either one makes the word unsure.
    """
    # `~` opens a home folder after `=` and `:` too, and zsh reads a leading `=`
    # as "the path of this command".
    words = _expand_braces(word)
    if words is None or any(re.search(r"^=|[=:]~", each) for each in words):
        return None
    return _plain_globs(words, base)


def _plain_globs(words: list[str], base: str) -> list[str] | None:
    if all(not re.search(r"[*?\[]", word) or _glob_is_plain(word, base) for word in words):
        return [word.translate(_SHOW) for word in words]
    return None


def program_expansion(value: str, base: str) -> list[str] | None:
    """What a Unix tool on Windows makes of *value*, or None when unsure.

    ``grep`` from Git Bash expands braces, globs and ``~`` in its own command
    line and drops quotes there, unless the argument holds a space.
    """
    if os.name != "nt" or re.search(r"\s", value):
        return [value]
    words = _expand_braces(value.replace("'", "").replace('"', ""))
    return None if words is None else _plain_globs(words, base)


def _expand_braces(word: str) -> list[str] | None:
    """*word* with every ``{a,b}`` spelled out; a ``{0}`` with no comma is text."""
    if not re.search(r"[{}]", word):
        return [word]
    if re.search(r"\{[^{},]*\.\.[^{},]*\}", word):
        return None  # `{a..z}` counts through characters, `/` among them
    word = re.sub(r"\{[^{},]*\}", lambda match: match[0].translate(_HIDE_BRACES), word)
    parts = _BRACES_RE.split(word)
    if any(re.search(r"[{}]", part) for part in parts):
        # Nested, or half a pair, which is text when no comma can split it.
        return None if "," in word else [word.translate(_HIDE_BRACES)]
    choices = [part.split(",") if index % 2 else [part] for index, part in enumerate(parts)]
    total = 1
    for choice in choices:
        total *= len(choice)
    if total > _MAX_BRACE_WORDS:
        return None
    return ["".join(picked) for picked in itertools.product(*choices)]


def _glob_is_plain(word: str, base: str) -> bool:
    """Whether the glob *word* can only name ordinary files below its fixed part."""
    if word.startswith("-"):
        # `-*` can name a file called `-R`; `--include=*.py` stays that flag.
        return re.match(r"--[\w-]+=", word.translate(_SHOW)) is not None
    sets = _BRACKETS_RE.findall(word)
    if "***" in word or any("/" in each for each in sets):
        return False
    # Any one character stands in for a set, which matches no less.
    word = _BRACKETS_RE.sub("?", word).translate(_SHOW)
    parts = [part for part in re.split(r"[\\/]", word) if part not in ("", ".")]
    # `.*` matches `..` in Bash before 5.2.
    if any(part.startswith(".") and fnmatch.fnmatchcase("..", part) for part in parts):
        return False
    if word.startswith(("/", "\\", "~")) or ".." in parts:
        return True  # judged as a path outside the repo by its fixed part
    return not base or _matches_are_plain(base, parts)


def _matches_are_plain(base: str, parts: list[str]) -> bool:
    """Whether nothing the glob reaches below *base* is a link or reads as a flag."""
    budget = itertools.count(1)
    level = [(base, tuple(parts))]
    seen: set[tuple[str, tuple[str, ...]]] = set()
    while level:
        step = level.pop()
        if step in seen:
            continue
        seen.add(step)
        folder, rest = step
        further = _glob_step(folder, rest, budget)
        if further is None or (folder == base and _names_a_flag(folder, rest[0])):
            return False
        level.extend(further)
    return True


def _glob_step(
    folder: str, rest: tuple[str, ...], budget: Iterator[int]
) -> list[tuple[str, tuple[str, ...]]] | None:
    """What is left to look at after the first part of *rest*, or None when unsure.

    A folder that is not there matches nothing, so the word reaches the program
    as written and is judged as that path. One that cannot be listed is unsure.
    """
    part, after = rest[0], rest[1:]
    if not re.search(r"[*?]", part):
        path = os.path.join(folder, part)
        if _is_link(path):
            return None
        return [(path, after)] if after else []
    # `**` is any depth in zsh and one level in Bash: look at both.
    further = [(folder, after)] if part == "**" and after else []
    entries = _entries(folder)
    if entries is None:
        return None
    for entry in entries:
        if next(budget) > _MAX_GLOB_ENTRIES:
            return None
        if not _matches(entry.name, part):
            continue
        if _is_link(entry.path):
            return None
        if entry.is_dir(follow_symlinks=False):
            further += [(entry.path, after)] if after else []
            further += [(entry.path, rest)] if part == "**" else []
    return further


def _entries(folder: str) -> list[os.DirEntry[str]] | None:
    """The first entries of *folder*, one more than a glob may look at, or None when unsure."""
    try:
        with os.scandir(folder) as entries:
            return list(itertools.islice(entries, _MAX_GLOB_ENTRIES + 1))
    except OSError as error:
        return [] if error.errno in _NOT_THERE else None


def _matches(name: str, part: str) -> bool:
    """Whether the glob *part* matches *name* in a shell that may ignore case."""
    hidden = name.startswith(".") and not part.startswith(".")
    return not hidden and fnmatch.fnmatchcase(name.lower(), part.lower())


def _names_a_flag(folder: str, part: str) -> bool:
    """Whether a glob at the start of a word can become a file called ``-R``."""
    if not part.startswith(("*", "?")):
        return False
    return any(e.name.startswith("-") and _matches(e.name, part) for e in _entries(folder) or [])


#: Nothing has this name. Windows says EINVAL for one it cannot hold, such as ``a|b``.
_NOT_THERE = frozenset({errno.ENOENT, errno.ENOTDIR, errno.EINVAL})


def _is_link(path: str) -> bool:
    """A symlink, or a Windows junction (``os.path.isjunction`` needs Python 3.12).

    True as well for a name that is there and cannot be looked at.
    """
    try:
        found = os.lstat(path)
    except OSError as error:
        return error.errno not in _NOT_THERE
    return stat.S_ISLNK(found.st_mode) or getattr(found, "st_reparse_tag", 0) == _JUNCTION_TAG
