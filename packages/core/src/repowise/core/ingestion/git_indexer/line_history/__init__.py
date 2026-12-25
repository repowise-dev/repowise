"""Who last wrote each line of many files, read in one pass instead of one ``git blame`` per file.

``git blame`` starts a process per file, and each walks the history again. Here
git is asked a handful of questions about the whole history at once:

1. :mod:`._changes` - which commit made which version (blob) of which path.
   Trees only, no file is opened.
2. :mod:`._trace` - each file's chain of versions back to where it began,
   through renames and merges, by the rules ``git blame`` follows.
3. :mod:`._scratch` - git's own diff of every pair of versions on those
   chains, and git's own rename detection, each in bulk.

The lines of a file are then handed down its chain in memory, so the answer is
the one ``git blame`` gives, line for line. Where a chain is not certain the
file gets no answer here and is blamed as before; a failed or refused pass
answers nothing. Each run also compares a few files with ``git blame`` and
drops every answer when one differs.
"""

from ._git import StopSignal
from ._read import read_line_history
from ._result import LineHistory

__all__ = ["LineHistory", "StopSignal", "read_line_history"]
