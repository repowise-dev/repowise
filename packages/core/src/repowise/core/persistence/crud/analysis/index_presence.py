"""Which stored rows belong to a file the index holds now.

A file can leave the index and come back: a branch switch, a revert, an
exclude pattern. What a person recorded on it (a triaged finding, its note)
and its measured coverage stay stored meanwhile, so every read that lists or
counts rows for a surface filters here. Only three kinds of read do not: one
that asks for ``open`` findings alone (an open row never outlives its file), a
lookup by id, and the writers and scorers a returning file is matched by.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import and_, func, literal, or_, select

from ...models import DeadCodeFinding, GraphNode


def _file_node(model: Any, *where: Any) -> Any:
    return (
        select(GraphNode.id)
        .where(
            GraphNode.repository_id == model.repository_id, GraphNode.node_type == "file", *where
        )
        .exists()
    )


def on_indexed_file(model: Any) -> Any:
    """Rows of *model* (any table with ``file_path``) whose file has a file node."""
    return _file_node(model, GraphNode.node_id == model.file_path)


def untriaged(model: Any) -> Any:
    """Findings of *model* (health or dead code) no person triaged.

    The only ones a new run or a prune may delete: the rest wait for their file.
    """
    return model.status == "open"


def finding_in_index(model: Any) -> Any:
    """Findings of *model* (health or dead code) a list over several statuses may show."""
    present = [untriaged(model), on_indexed_file(model)]
    if model is DeadCodeFinding:
        # A zombie package's path is a folder: it is there while a file under it is.
        folder = model.file_path + literal("/")
        under = func.substr(GraphNode.node_id, 1, func.length(folder)) == folder
        present.append(and_(model.kind == "zombie_package", _file_node(model, under)))
    return or_(*present)


__all__ = ["finding_in_index", "on_indexed_file", "untriaged"]
