from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import TypedDict

from sqlalchemy import Row, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.doc_drift.extractor import extract, is_own_prose, symbol_name
from repowise.core.analysis.doc_drift.models import DocReference, DriftKind
from repowise.core.exclusion import build_exclude_spec, is_excluded
from repowise.core.ingestion.source_reader import read_source
from repowise.core.persistence import crud
from repowise.core.persistence.batches import rows_in
from repowise.core.persistence.models import GraphNode, WikiSymbol
from repowise.server.schemas.symbols import SymbolDocument, SymbolDocumentsResponse

_RENDERED_MARKDOWN = (".md", ".markdown")
DOCUMENT_SYMBOL_LIMIT = 50


class DocumentSymbol(TypedDict):
    symbol_id: str
    name: str
    kind: str
    file_path: str
    line: int
    section: str


def _protected(path: Path) -> bool:
    return any(
        part.casefold() in (".git", ".repowise", ".env") or part.casefold().startswith(".env.")
        for part in path.parts
    )


def _read_mentions(
    root: Path, file_path: str, *, eligible: set[str] | None = None, literal: bytes | None = None
) -> list[DocReference]:
    try:
        target = (root / file_path).resolve().relative_to(root.resolve())
        if target.suffix.lower() not in _RENDERED_MARKDOWN or _protected(target):
            return []
        if eligible is not None and (
            target.as_posix() not in eligible or not (root / target).is_file()
        ):
            return []
    except (OSError, RuntimeError, ValueError):
        return []
    source = read_source(root, target.as_posix(), allow_extracted=False)
    if not source or (literal is not None and literal not in source):
        return []
    return [
        ref
        for ref in extract(source.decode("utf-8", errors="replace"), file_path)
        if ref.kind == DriftKind.SYMBOL
    ]


def _qualifier_matches(qualifier: str, parent_name: str | None, file_path: str) -> bool:
    parent = (parent_name or "").replace("::", ".").rsplit(".", 1)[-1]
    return qualifier in (parent, Path(file_path).stem)


def _link_mentions(
    mentions: list[DocReference], rows: list[Row]
) -> dict[str, tuple[Row, DocReference]]:
    by_name: dict[str, list[Row]] = defaultdict(list)
    for row in rows:
        by_name[row.name].append(row)

    found: dict[str, tuple[Row, DocReference]] = {}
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
            found.setdefault(row.symbol_id, (row, ref))
    return found


async def _symbol_rows(session: AsyncSession, repo_id: str, names: Iterable[str]) -> list[Row]:
    query = select(
        WikiSymbol.symbol_id,
        WikiSymbol.name,
        WikiSymbol.kind,
        WikiSymbol.file_path,
        WikiSymbol.parent_name,
    ).where(WikiSymbol.repository_id == repo_id)
    return await rows_in(session, query, WikiSymbol.name, names)


async def load_document_symbols(
    session: AsyncSession, repo_id: str, repo_path: str, file_path: str
) -> list[DocumentSymbol]:
    if Path(file_path).suffix.lower() not in _RENDERED_MARKDOWN or not is_own_prose(file_path):
        return []
    mentions = await asyncio.to_thread(_read_mentions, Path(repo_path), file_path)
    rows = await _symbol_rows(session, repo_id, (symbol_name(ref.raw) for ref in mentions))
    return [
        DocumentSymbol(
            symbol_id=row.symbol_id,
            name=row.name,
            kind=row.kind,
            file_path=row.file_path,
            line=ref.line,
            section=ref.section,
        )
        for row, ref in _link_mentions(mentions, rows).values()
    ]


def _scan_documents(
    repo_path: str, paths: Iterable[str], name: str, symbol_id: str, rows: list[Row]
) -> SymbolDocumentsResponse:
    root = Path(repo_path)
    if not repo_path or not root.is_dir():
        return SymbolDocumentsResponse(
            documents=[], truncated=False, unavailable="checkout_missing"
        )

    spec = build_exclude_spec(root)
    eligible = {
        path
        for path in paths
        if is_own_prose(path) and not _protected(Path(path)) and not is_excluded(path, spec)
    }
    documents: list[SymbolDocument] = []
    literal = name.encode()
    for path in sorted(eligible):
        mentions = _read_mentions(root, path, eligible=eligible, literal=literal)
        if not mentions:
            continue
        match = _link_mentions(mentions, rows).get(symbol_id)
        if match is None:
            continue
        if len(documents) == DOCUMENT_SYMBOL_LIMIT:
            return SymbolDocumentsResponse(documents=documents, truncated=True, unavailable=None)
        _, ref = match
        documents.append(
            SymbolDocument(
                file_path=path,
                line=ref.line,
                section=ref.section,
                matched_token=ref.raw,
            )
        )
    return SymbolDocumentsResponse(documents=documents, truncated=False, unavailable=None)


async def load_symbol_documents(
    session: AsyncSession, repo_path: str, symbol: WikiSymbol
) -> SymbolDocumentsResponse:
    path = GraphNode.node_id
    query = select(path).where(
        GraphNode.repository_id == symbol.repository_id,
        crud.indexed_file(),
        or_(*(func.lower(path).endswith(ext) for ext in _RENDERED_MARKDOWN)),
    )
    paths = (await session.scalars(query)).all()
    rows = await _symbol_rows(session, symbol.repository_id, [symbol.name])
    return await asyncio.to_thread(
        _scan_documents, repo_path, paths, symbol.name, symbol.symbol_id, rows
    )
