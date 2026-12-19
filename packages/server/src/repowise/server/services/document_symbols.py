"""Resolve code mentions on a repository Markdown file's Documentation tab."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from pathlib import Path
from typing import TypedDict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.doc_drift.extractor import extract, is_own_prose, symbol_name
from repowise.core.analysis.doc_drift.models import DocReference, DriftKind
from repowise.core.ingestion.source_reader import read_source
from repowise.core.persistence.batches import rows_in
from repowise.core.persistence.models import WikiSymbol

_RENDERED_MARKDOWN = (".md", ".markdown")
DOCUMENT_SYMBOL_LIMIT = 50


class DocumentSymbol(TypedDict):
    symbol_id: str
    name: str
    kind: str
    file_path: str
    line: int
    section: str


def _read_mentions(root: Path, file_path: str) -> list[DocReference]:
    try:
        target = (root / file_path).resolve().relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return []
    if target.suffix.lower() not in _RENDERED_MARKDOWN or any(
        part.casefold() in (".git", ".repowise") or part.casefold().startswith(".env.")
        for part in target.parts
    ):
        return []
    source = read_source(root, file_path, allow_extracted=False)
    if not source:
        return []
    return [
        ref
        for ref in extract(source.decode("utf-8", errors="replace"), file_path)
        if ref.kind == DriftKind.SYMBOL
    ]


def _qualifier_matches(qualifier: str, parent_name: str | None, file_path: str) -> bool:
    parent = (parent_name or "").replace("::", ".").rsplit(".", 1)[-1]
    return qualifier in (parent, Path(file_path).stem)


def _link_mentions(mentions: list[DocReference], rows: list) -> list[DocumentSymbol]:
    by_name: dict[str, list] = defaultdict(list)
    for row in rows:
        by_name[row.name].append(row)

    found: dict[str, DocumentSymbol] = {}
    for ref in mentions:
        parts = ref.target.replace("::", ".").split(".")
        candidates = by_name[parts[-1]]
        if len(parts) > 1:
            candidates = [
                row
                for row in candidates
                if _qualifier_matches(parts[-2], row.parent_name, row.file_path)
            ]
        if len(candidates) == 1:
            row = candidates[0]
            found.setdefault(
                row.symbol_id,
                {
                    "symbol_id": row.symbol_id,
                    "name": row.name,
                    "kind": row.kind,
                    "file_path": row.file_path,
                    "line": ref.line,
                    "section": ref.section,
                },
            )
    return list(found.values())


async def load_document_symbols(
    session: AsyncSession, repo_id: str, repo_path: str, file_path: str
) -> list[DocumentSymbol]:
    """Return resolved symbols in order of their first unambiguous mention."""
    if Path(file_path).suffix.lower() not in _RENDERED_MARKDOWN or not is_own_prose(file_path):
        return []
    mentions = await asyncio.to_thread(_read_mentions, Path(repo_path), file_path)
    query = select(
        WikiSymbol.symbol_id,
        WikiSymbol.name,
        WikiSymbol.kind,
        WikiSymbol.file_path,
        WikiSymbol.parent_name,
    ).where(WikiSymbol.repository_id == repo_id)
    rows = await rows_in(
        session, query, WikiSymbol.name, (symbol_name(ref.raw) for ref in mentions)
    )
    return _link_mentions(mentions, rows)
