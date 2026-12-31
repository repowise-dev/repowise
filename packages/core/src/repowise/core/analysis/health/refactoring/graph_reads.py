"""What the plans of one file read of the rest of the repository, as one short string.

A call, an import, a subclass or a module label elsewhere can move the Split File, Move
Method and Extract Class plans of a file nobody edited. An index keeps this string for
every file that has one, and the next update judges the files whose string moved.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from typing import Any

from ...graph_view import is_extended
from .models import RefactoringContext
from .move_method import MoveMethodDetector
from .split_file import read_of_graph

#: The kinds of plan the string covers.
GRAPH_PLANS: tuple[str, ...] = ("split_file", "move_method", "extract_class")

#: In place of the string of a file that could not be read: it is judged every time.
UNREAD = "unread"


def graph_reads(
    ctx: RefactoringContext,
    class_ids: Iterable[str],
    split_types: Iterable[str] | None = (),
) -> str | None:
    """*ctx*'s string, ``None`` when the graph says nothing its plans could turn on.

    *split_types* are its types that another file also declares, ``None`` when unknown. *ctx*
    needs no classes: without them Move Method finds every method it could plan for.
    The users of a class are left out: an update counts them for every plan.
    """
    if ctx.graph is None:
        return None
    moves = [(s.target_symbol, s.plan, s.evidence, s.blast_radius) for s in _MOVES.detect(ctx)]
    read = (
        read_of_graph(ctx),
        moves,
        sorted(class_id for class_id in class_ids if is_extended(ctx.graph, class_id)),
        "unknown" if split_types is None else sorted(split_types),
    )
    if not any(read):
        return None
    return _digest(read)


def beside_graph(labels: Mapping[str, str], split: Mapping[str, Iterable[str]] | None) -> str:
    """What the strings read that is no node or edge, as one short string: the module label
    of every file, and the types with parts in other files, some of which no graph holds."""
    types = None if split is None else sorted((path, sorted(names)) for path, names in split.items())
    return _digest((sorted(labels.items()), types))


def _digest(value: Any) -> str:
    return hashlib.blake2b(repr(value).encode("utf-8", "replace"), digest_size=8).hexdigest()


_MOVES = MoveMethodDetector()
