"""Which documents are records of the past rather than descriptions of the present.

A dated note, a finished plan or the docs of an old release names the tree as
it was, or as somebody once meant it to be. The tree today cannot refute that,
so a reference in one that resolves nowhere is uncheckable, not drift. Such a
document is still read: what it names correctly stays in the reverse view.

Decided from the path alone, by what a project calls the file or its folders.
Never from the text: a living guide carries dates too, in its front matter, a
"last updated" line or an example. Decision records are not listed, because
teams keep accepted ones current as often as not; a dated or archived one is
caught by those rules.
"""

from __future__ import annotations

import re
from functools import lru_cache

from .constants import HISTORICAL_STEM_RE

# ``2026-04-02``, ``2026_04``, ``20260402``: a calendar date standing apart from
# the letters and digits around it. Year and month need a separator, so a
# number that merely starts like a year is not a date.
_DATE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:19|20)\d\d"
    r"(?:([-_.])(?:0[1-9]|1[0-2])(?:\1(?:0[1-9]|[12]\d|3[01]))?|(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))"
    r"(?![A-Za-z0-9])"
)

# ``version-history.md``, ``history-versions.md``, ``version_log.md``.
_VERSION_LOG_STEM_RE = re.compile(
    r"^(?:versions?[-_]?(?:history|log)|history[-_]?versions?)$", re.I
)

# Folders whose documents are records. ``plans/`` and ``design-plans/`` hold
# what somebody intended: a path in one may be a file the plan deletes, or one
# that was built under another name.
_RECORD_DIR_RE = re.compile(
    r"^(?:archived(?:[-_].+)?|(?:.+[-_])?plans?|_?blogs?|_posts|"
    r"\.?changesets?|change[-_]?logs?(?:\.d)?|release[-_]?notes?)$",
    re.I,
)

# The docs of one release: ``3.1.4/``, ``v2.10/``, ``version-3.0/``. A bare
# major (``v2/``) is as often the current API, so it does not count.
_RELEASE_DIR_RE = re.compile(r"^(?:v|version[-_]?)?\d+\.\d+(?:\.\d+)*$", re.I)

# ``archive/`` is also what a package that handles archives is called, so it
# counts only at the top of the tree or somewhere below one of these.
_ARCHIVE_DIR_RE = re.compile(r"^_?archives?$", re.I)
_PROSE_DIR_RE = re.compile(r"^(?:docs?|documentation|openspec|specs|notes|rfcs?|adrs?)$", re.I)


@lru_cache(maxsize=4096)
def is_historical_record(rel_path: str) -> bool:
    """Whether the document at *rel_path* records the past, so the tree cannot refute it."""
    *folders, name = rel_path.split("/")
    stem = name.rpartition(".")[0] or name
    if HISTORICAL_STEM_RE.match(stem) or _VERSION_LOG_STEM_RE.match(stem) or _DATE_RE.search(stem):
        return True
    below_prose = False
    for depth, folder in enumerate(folders):
        if _RECORD_DIR_RE.match(folder) or _RELEASE_DIR_RE.match(folder) or _DATE_RE.search(folder):
            return True
        if _ARCHIVE_DIR_RE.match(folder) and (depth == 0 or below_prose):
            return True
        below_prose = below_prose or bool(_PROSE_DIR_RE.match(folder))
    return False
