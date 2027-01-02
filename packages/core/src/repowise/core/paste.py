"""One value as a word of a command a person pastes.

On Windows the same line may reach cmd.exe, PowerShell or Git Bash, which share
one quoting: double quotes around text that holds nothing any of them reads
inside double quotes. Anything else has no safe spelling, so it is not printed.
Ceiling: Git Bash also rewrites what it takes for a path. A leading ``/folder``
becomes a path under its install, which ``config set`` warns about. The other
shapes an ordinary value can have are not printed; an odd one may still change,
but stays one word.
For a command this process runs itself use :mod:`repowise.core.command_runner`.
"""

from __future__ import annotations

import re
import shlex
import sys

_WINDOWS = sys.platform == "win32"

# PowerShell splits ``-a.b`` and ``-a:b`` in two.
_PLAIN = re.compile(r"(?!-[^.:]*[.:])[A-Za-z0-9_:./=+-]+")

# A curly double quote ends a string in PowerShell as a straight one does.
_READ_INSIDE_QUOTES = frozenset('"%!$`\u201c\u201d\u201e')

# Git Bash turns each ``/`` that starts a path into a Windows path (``a=/b``, ``{/b``,
# ``-I/b``), but not the one of a URL, a drive or a server.
_PATH_START = re.compile(r"[A-Za-z][\w+.-]+://\w|[A-Za-z]:/(?!/)|//[\w.-]+/\w|(?=/[\w.-]{2})/")
_GIT_BASH_OWN = re.compile(r"/(?:(?i:tmp|dev)|\.\.)(?![\w.-])")
_INNER_START = re.compile(
    r"(?<![\w./\]*? -])(?<!\w[)}])/|(?<!\w)-[A-Za-z]/|[/\\][^:]*:\."
)


def _git_bash_rewrites(text: str) -> bool:
    start = _PATH_START.match(text)
    if start is None and text.startswith("/"):
        return True
    return bool(_GIT_BASH_OWN.match(text) or _INNER_START.search(text, start.end() if start else 0))


def paste_word(text: str) -> str | None:
    """*text* as one word in the shells of this system, or ``None`` when none is safe."""
    if not _WINDOWS:
        return shlex.quote(text)
    if text.startswith(",") or any(map(_git_bash_rewrites, text.split(","))):
        return None
    if _PLAIN.fullmatch(text):
        return text
    # PowerShell 5.1 drops an empty word. A last backslash would escape the closing
    # quote, and Git Bash reads two as one.
    if not text or not text.isprintable() or text.endswith("\\") or "\\\\" in text:
        return None
    if _READ_INSIDE_QUOTES & set(text):
        return None
    return f'"{text}"'


def paste_path(path: str) -> str:
    """:func:`paste_word` for a path, or ``<path>`` to fill in by hand."""
    return paste_word(path) or paste_word(path.replace("\\", "/")) or "<path>"
