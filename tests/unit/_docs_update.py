"""Run both writes of a docs-mode update from one set of inputs, as the command does."""

from __future__ import annotations

from dataclasses import fields
from typing import Any

from repowise.cli.commands.update_cmd.full_persist import (
    DocsSave,
    IndexSave,
    save_docs,
    save_index,
)
from repowise.core.pipeline.incremental.graph import persisted_paths


def _only(cls: type, inputs: dict[str, Any]) -> Any:
    names = {f.name for f in fields(cls)}
    return cls(**{key: value for key, value in inputs.items() if key in names})


async def write_docs_update(**inputs: Any) -> int:
    """The index write, then the documentation write; returns the page count."""
    parsed = inputs.get("parsed_files") or []
    inputs.setdefault(
        "changed_paths",
        [p.file_info.path for p in parsed]
        if inputs.get("reconcile_full_scope")
        else persisted_paths(inputs["file_diffs"], inputs["graph_builder"]),
    )
    if inputs.get("reconcile_full_generation"):
        inputs["full_generation_page_ids"] = {p.page_id for p in inputs["generated_pages"]}
    index = _only(IndexSave, inputs)
    await save_index(index)
    docs = _only(DocsSave, inputs)
    docs.pending_page_ids = index.pending_page_ids
    docs.captured_shas = index.captured_shas
    docs.vector_cleanup_ids = set(index.vector_cleanup_ids)
    return await save_docs(docs)
