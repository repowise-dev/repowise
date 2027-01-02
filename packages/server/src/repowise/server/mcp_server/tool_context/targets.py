"""Single-target resolution for get_context.

``_resolve_one_target`` resolves one target through the ladder in
``resolution`` and runs the card sections in wire order. The ``docs`` block
lives here; every other section (triage signals, ownership, last_change,
decisions, freshness, KG layer/tour, the opt-in enrichment blocks) lives in
``sections``.
"""

from __future__ import annotations

import contextlib
import json
import re
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.communities import has_community
from repowise.core.generation.models import compute_page_id
from repowise.core.ids import framework_asset_path
from repowise.core.ingestion.cohesion import NON_USE_HINTS, is_written_import
from repowise.core.ingestion.models import (
    NON_DEPENDENCY_EDGE_TYPES,
    SYMBOL_USE_EDGE_TYPES,
)
from repowise.core.ingestion.resolution_basis import is_guess, supports_claim
from repowise.core.ingestion.symbol_identity import file_of_symbol, make_symbol_id
from repowise.core.persistence.crud import get_graph_node, get_page
from repowise.core.persistence.crud.tombstoned_pages import TOMBSTONE, file_backed_page
from repowise.core.persistence.models import (
    GraphEdge,
    GraphNode,
    Page,
    Repository,
    WikiSymbol,
)
from repowise.server.mcp_server._basis import call_resolution_basis, open_callers, same_file_basis
from repowise.server.mcp_server._budget import OmissionCollector, cap_collection
from repowise.server.mcp_server._helpers import (
    LIKE_ESCAPE,
    clean_signature,
    escape_like,
    filter_dicts_by_key,
    filter_path_list,
    is_excluded,
    no_source_field,
    serves_no_source,
)
from repowise.server.mcp_server._index_state import index_state_key
from repowise.server.mcp_server._references import path_identity, symbol_identity
from repowise.server.mcp_server._symbol_facts import symbol_card_facts
from repowise.server.mcp_server._symbol_lookup import (
    declared_bodies,
    is_header_declaration,
    match_note,
    spotlight_owners,
)
from repowise.server.mcp_server.tool_context.enrichment import _MIN_CALL_CONFIDENCE
from repowise.server.mcp_server.tool_context.files import files_section
from repowise.server.mcp_server.tool_context.preview import (  # noqa: F401  (re-exported)
    _NO_SYMBOL_SUMMARY_SUFFIX,
    _file_preview_async,
    _markdown_headings,
    _outline_lines,
    _preview_summary,
    _rst_headings,
    _rst_table_lines,
)
from repowise.server.mcp_server.tool_context.preview import (
    _file_preview as _file_preview,
)
from repowise.server.mcp_server.tool_context.resolution import (  # noqa: F401  (re-exported)
    ResolvedTarget,
    TargetQuery,
    _did_you_mean,
    _size_exclusion_note,
    resolve_target,
)
from repowise.server.mcp_server.tool_context.sections import (  # noqa: F401  (re-exported)
    _MAX_CANDIDATES,
    _MAX_DECISION_HISTORY,
    CardSection,
    CardState,
    _agent_provenance,
    _call_graph_section,
    _changes_section,
    _community_section,
    _days_since_last_change,
    _decision_lanes,
    _decisions_section,
    _doc_drift_section,
    _freshness_section,
    _git_meta_row,
    _governing_decision_titles,
    _health_section,
    _identity_section,
    _kg_section,
    _last_change_section,
    _metrics_section,
    _ownership_section,
    _page_freshness,
    _parent_page_section,
    _references_section,
    _skeleton_section,
    _tombstone_section,
    _triage_section,
)

#: How many users of a symbol the card carries. The file target's
#: ``imported_by`` is uncapped; whether that asymmetry is intended is unknown.
_MAX_USED_BY = 20

#: Bound parameters per rank lookup. SQLite's ceiling is 999 before 3.32 and
#: 32,766 after, and which applies depends on the libsqlite3 linked at runtime.
_RANK_LOOKUP_CHUNK = 500

#: Rows the compact symbol list carries unless ``include=["symbols"]``. The
#: head of a file is mostly constants and type vars; ranked, 15 rows cover a
#: file's types and functions in most real files.
_SYMBOL_CAP = 15

# Card rank by ``SymbolKind``: the types a file defines, then its callables,
# then values. Wider than the budgeter's ``symbol_priority`` table, which
# ranks ``type_alias``, ``impl`` and ``module`` with variables.
_TYPE_KINDS = frozenset(
    {"class", "interface", "struct", "trait", "enum", "type", "type_alias", "impl", "module"}
)
_CALLABLE_KINDS = frozenset({"function", "method", "macro", "decorator"})


def _kind_rank(kind: str | None) -> int:
    kind = (kind or "").lower()
    return 0 if kind in _TYPE_KINDS else 1 if kind in _CALLABLE_KINDS else 2


async def _compact_symbol_rows(
    session: AsyncSession, repo_id: str, file_path: str, symbols: Any
) -> list[dict[str, Any]]:
    """Compact rows ranked by kind, then PageRank, then start line.

    ``symbol_id`` is omitted when it is exactly ``path::name``, which the
    reader can rebuild; methods and overload variants keep theirs, because a
    bare ``path::name`` does not resolve them uniquely.
    """
    res = await session.execute(
        select(GraphNode.node_id, GraphNode.pagerank).where(
            GraphNode.repository_id == repo_id,
            GraphNode.file_path == file_path,
        )
    )
    rank = {node_id: float(pr or 0.0) for node_id, pr in res.all()}
    path = path_identity(file_path)
    scored = []
    for s in symbols:
        row: dict[str, Any] = {
            "name": s.name,
            "kind": s.kind,
            "signature": clean_signature(s.signature),
            "line": s.start_line,
        }
        sid = symbol_identity(s.symbol_id)
        if sid != make_symbol_id(path, s.name):
            row["symbol_id"] = sid
        scored.append(
            ((_kind_rank(s.kind), -rank.get(s.symbol_id, 0.0), s.start_line or 0), row)
        )
    scored.sort(key=lambda pair: pair[0])
    return [row for _, row in scored]


# The default file card is the symbol list; the skeleton is opt-in via
# ``include=["skeleton"]``. An auto-upgraded card was mostly source text, which
# a direct Read serves more cheaply, so measure card sizes before restoring one.


def _synthesize_structural_summary(file_path: str, classes: list[str], functions: list[str]) -> str:
    """Build a deterministic 1-line summary when no LLM-generated summary exists.

    Used in --index-only mode (no wiki pages) and as a fallback when an LLM
    page predates the summary column. Always returns a non-empty string so the
    agent never sees a missing field.
    """
    name = file_path.rsplit("/", 1)[-1]
    parts: list[str] = []
    if classes:
        head = ", ".join(classes[:3])
        more = f" (+{len(classes) - 3} more)" if len(classes) > 3 else ""
        parts.append(f"defines {head}{more}")
    if functions:
        head = ", ".join(functions[:3])
        more = f" (+{len(functions) - 3} more)" if len(functions) > 3 else ""
        parts.append(f"function{'s' if len(functions) > 1 else ''} {head}{more}")
    if not parts:
        return f"{name}: {_NO_SYMBOL_SUMMARY_SUFFIX}"
    return f"{name}: " + "; ".join(parts) + "."


async def _resolve_one_target(
    session: AsyncSession,
    repository: Repository,
    target: str,
    include: set[str] | None,
    compact: bool = False,
    *,
    exclude_spec: Any = None,
    repo_root: Any = None,
    collector: OmissionCollector | None = None,
    as_of_ts: datetime | None = None,
    rename_to: str | None = None,
) -> dict:
    """Resolve a single target and return its full context."""
    query = TargetQuery(
        session,
        repository,
        target,
        include,
        compact,
        exclude_spec=exclude_spec,
        repo_root=repo_root,
        collector=collector,
        as_of_ts=as_of_ts,
        rename_to=rename_to,
    )
    resolved = await resolve_target(query)
    if isinstance(resolved, dict):
        return resolved
    card = CardState(query, resolved)
    _identity_section(card)
    if _tombstone_section(card):
        return card.data
    for section in _CARD_SECTIONS:
        await section(card)
    return card.data


async def _docs_section(card: CardState) -> None:
    # "full_doc" implies "docs".
    if not (card.default_on("docs") or card.wants("full_doc")):
        return
    docs: dict[str, Any] = {}
    await _DOCS_BY_TYPE[card.resolved.target_type](card, docs)
    card.data["docs"] = docs


def _file_page_docs(card: CardState, docs: dict[str, Any]) -> None:
    page = card.page
    if page is None:
        return
    if page.title != f"File: {page.target_path}":
        # The generated title only repeats the path.
        docs["title"] = page.title
    docs["summary"] = page.summary or ""
    if card.wants("full_doc"):
        docs["content_md"] = page.content
        if page.digest:
            docs["digest_md"] = page.digest
    if page.human_notes:
        docs["human_notes"] = page.human_notes


async def _file_docs(card: CardState, docs: dict[str, Any]) -> None:
    target = card.target
    _file_page_docs(card, docs)
    res = await card.session.execute(
        select(WikiSymbol)
        .where(
            WikiSymbol.repository_id == card.repo_id,
            WikiSymbol.file_path == target,
        )
        .order_by(WikiSymbol.start_line, WikiSymbol.symbol_id)
    )
    symbols = res.scalars().all()
    classes = [s.name for s in symbols if s.kind == "class"]
    functions = [s.name for s in symbols if s.kind in ("function", "method")]
    # The skeleton already renders every signature with line bounds, so a
    # symbol list beside it would only double the response.
    full = not (card.want_skeleton or card.query.compact)
    if card.query.compact and not card.want_skeleton:
        await _compact_file_symbols(card, docs, symbols)
    elif full:
        _full_file_symbols(docs, symbols, classes, functions)
    if not docs.get("summary"):
        docs["summary"] = _synthesize_structural_summary(target, classes, functions)
    if full:
        await _file_importers_and_community(card, docs)
    # A symbol-less file still has content: one read serves counts and a
    # verbatim excerpt instead of a card that restates the filename.
    if not symbols:
        await _attach_file_preview(card, docs)


async def _compact_file_symbols(card: CardState, docs: dict[str, Any], symbols: Any) -> None:
    docs["symbols"] = await _compact_symbol_rows(card.session, card.repo_id, card.target, symbols)
    if not card.wants("symbols") and len(symbols) > _SYMBOL_CAP:
        docs["symbols"] = docs["symbols"][:_SYMBOL_CAP]
        # The budgeter's own total, so a later trim cannot report 15.
        docs["symbols_total"] = len(symbols)
        docs["symbols_truncated"] = {
            "shown": _SYMBOL_CAP,
            "total": len(symbols),
            "hint": "Pass include=['symbols'] for the full list.",
        }


def _full_file_symbols(
    docs: dict[str, Any], symbols: Any, classes: list[str], functions: list[str]
) -> None:
    docs["symbols"] = [
        {
            "name": s.name,
            "kind": s.kind,
            "signature": clean_signature(s.signature),
            "start_line": s.start_line,
            "end_line": s.end_line,
            "symbol_id": symbol_identity(s.symbol_id),
            "docstring": (s.docstring or "")[:400],
        }
        for s in symbols
    ]
    # Structure summary block — quick scan of what's in the file
    total_loc = max((s.end_line for s in symbols), default=0)
    avg_complexity = sum(s.complexity_estimate for s in symbols) / len(symbols) if symbols else 0
    docs["structure"] = {
        "classes": classes,
        "functions": functions,
        "symbol_count": len(symbols),
        "total_loc": total_loc,
        "avg_complexity": round(avg_complexity, 2),
    }


async def _file_importers_and_community(card: CardState, docs: dict[str, Any]) -> None:
    """``imported_by``, ``also_used_by`` and the file's community, on the full (non-compact) card."""
    # Non-reference edges (e.g. co-change) are excluded, or a file that merely
    # changes alongside this one reads as an importer.
    res = await card.session.execute(
        select(GraphEdge).where(
            GraphEdge.repository_id == card.repo_id,
            GraphEdge.target_node_id == card.target,
            GraphEdge.edge_type.notin_(NON_DEPENDENCY_EDGE_TYPES),
        )
    )
    # Ordered sets. A file with both kinds of link counts as an importer only.
    importers: dict[str, None] = {}
    users: dict[str, None] = {}
    for e in res.scalars().all():
        path = framework_asset_path(e.source_node_id) or e.source_node_id
        if is_written_import(e.edge_type, e.hint_source):
            importers[path] = None
        elif e.hint_source not in NON_USE_HINTS:
            users[path] = None
    docs["imported_by"] = filter_path_list(list(importers), card.query.exclude_spec)
    # Uses the source does not write as an import: a type of the same package, a framework link.
    others = [p for p in users if p not in importers]
    if others := filter_path_list(others, card.query.exclude_spec):
        docs["also_used_by"] = others
    # Community info (compact=False only, ~80 bytes)
    res = await card.session.execute(
        select(GraphNode).where(
            GraphNode.repository_id == card.repo_id,
            GraphNode.node_id == card.target,
        )
    )
    gn = res.scalar_one_or_none()
    if gn and has_community(gn.community_id):
        _cmeta: dict[str, Any] = {}
        with contextlib.suppress(json.JSONDecodeError, TypeError):
            _cmeta = json.loads(gn.community_meta_json or "{}")
        docs["community"] = {
            "id": gn.community_id,
            "label": _cmeta.get("label", ""),
        }


async def _attach_file_preview(card: CardState, docs: dict[str, Any]) -> None:
    if serves_no_source():
        docs["file_preview"] = no_source_field(card.target)
        return
    preview = await _file_preview_async(card.query.repo_root, card.target)
    if preview is not None:
        docs["file_preview"] = preview
        # Replace the stub summary with the preview's own counts.
        if docs.get("summary", "").endswith(_NO_SYMBOL_SUMMARY_SUFFIX):
            docs["summary"] = _preview_summary(card.target, preview)


async def _directory_docs(card: CardState, docs: dict[str, Any]) -> None:
    """A directory with no module page: its files with git history, capped as symbols are."""
    paths = sorted(r.file_path for r in await card.dir_rows())
    docs["summary"] = (
        f"{card.dir_path}: a directory with no module page; {len(paths)} file(s) "
        "under it have git history."
    )
    _cap_file_rows(card, docs, [{"path": p} for p in paths])


def _cap_file_rows(card: CardState, docs: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    """``docs["files"]``, capped as symbols are, the rest recoverable from the collector."""
    cap_collection(
        docs,
        "files",
        rows,
        _SYMBOL_CAP,
        card.query.collector,
        label=f"{card.target} :: docs.files beyond cap={_SYMBOL_CAP}",
    )
    # Agents asking "which files here lack tests" miss the opt-in from the
    # tool description alone, so a cut list names it.
    if len(rows) > _SYMBOL_CAP and not card.wants("files"):
        docs["files_all"] = 'include=["files"]'


async def _module_docs(card: CardState, docs: dict[str, Any]) -> None:
    page = card.page
    if page is None:
        await _directory_docs(card, docs)
        return
    exclude_spec = card.query.exclude_spec
    docs["title"] = page.title
    docs["summary"] = page.summary or ""
    if card.wants("full_doc"):
        docs["content_md"] = page.content
        # Questions, identifiers, public API and git signals: kept off the
        # reader's page body, served to agents beside it.
        if page.digest:
            docs["digest_md"] = page.digest
    # Non-file children only; file children are in "files" below.
    res = await card.session.execute(
        select(Page)
        .where(
            Page.repository_id == card.repo_id,
            Page.parent_page_id == page.id,
            Page.page_type != "file_page",
        )
        .order_by(Page.display_order, Page.target_path)
    )
    child_pages = res.scalars().all()
    if child_pages:
        docs["children"] = filter_dicts_by_key(
            [
                {
                    "title": ch.title,
                    "target_path": ch.target_path,
                    "page_type": ch.page_type,
                }
                for ch in child_pages
            ],
            "target_path",
            exclude_spec,
        )
    await _module_file_docs(card, page, docs)


async def _module_file_docs(card: CardState, page: Page, docs: dict[str, Any]) -> None:
    """The module's file pages, ranked by PageRank and capped.

    A large module's whole file list outweighs its page, so uncapped it cost
    the page body and digest their room in the budget.
    """
    res = await card.session.execute(
        select(Page).where(
            Page.repository_id == card.repo_id,
            Page.page_type == "file_page",
            Page.freshness_status != TOMBSTONE,
            Page.target_path.like(f"{escape_like(page.target_path)}/%", escape=LIKE_ESCAPE),
        )
    )
    file_pages = res.scalars().all()
    rows = filter_dicts_by_key(
        [
            {
                "path": f.target_path,
                # The title ("File: <path>") repeats the path.
                "description": (f.summary or "").strip()[:160],
                "confidence_score": f.confidence,
            }
            for f in file_pages
        ],
        "path",
        card.query.exclude_spec,
    )
    rank = await _file_ranks(card, {row["path"] for row in rows})
    rows.sort(key=lambda row: (-rank[row["path"]], row["path"]))
    _cap_file_rows(card, docs, rows)


async def _symbol_docs(card: CardState, docs: dict[str, Any]) -> None:
    # In index-only mode the symbol may exist as a graph node with no
    # WikiSymbol row, so the node carries the fields it has and the rest are
    # simply absent rather than faked.
    sym_matches = card.resolved.sym_matches
    sym = sym_matches[0] if sym_matches else card.resolved.graph_symbol
    docs["name"] = sym.name
    docs["kind"] = sym.kind
    docs["file_path"] = sym.file_path
    for attr, key in (
        ("qualified_name", "qualified_name"),
        ("signature", "signature"),
        ("docstring", "docstring"),
    ):
        value = getattr(sym, attr, None)
        if value:
            docs[key] = clean_signature(value) if attr == "signature" else value
    # File page summary (full content gated behind include=["full_doc"])
    sym_page = await file_backed_page(card.session, card.repo_id, sym.file_path)
    if sym_page is not None and sym_page.freshness_status == TOMBSTONE:
        sym_page = None
    if sym_page is not None:
        docs["file_summary"] = sym_page.summary or ""
    if card.wants("full_doc"):
        await _symbol_documentation(card, sym, sym_page, docs)
    await _symbol_used_by(card, sym, docs)
    # Opt in: get_symbol carries them by default; the card stays its default size.
    sym_node_id = getattr(sym, "symbol_id", None) or getattr(sym, "node_id", None)
    if card.wants("facts") and sym_node_id:
        docs.update(
            await symbol_card_facts(
                card.session, card.repo_id, sym_node_id, card.query.exclude_spec
            )
        )
    if sym_matches:
        await _match_fields(card, sym, len(sym_matches), docs)
    # Candidates
    if len(sym_matches) > 1:
        docs["candidates"] = filter_dicts_by_key(
            [
                {
                    "name": m.name,
                    "kind": m.kind,
                    "file_path": m.file_path,
                    "symbol_id": symbol_identity(m.symbol_id),
                }
                for m in sym_matches[1:5]
            ],
            "file_path",
            card.query.exclude_spec,
        )


async def _match_fields(card: CardState, sym: Any, matches: int, docs: dict[str, Any]) -> None:
    """``match_note`` when *sym* is not the exact unique match, and a header
    declaration's ``definition``."""
    if note := match_note(card.query.target, sym, matches):
        docs["match_note"] = note
    if not is_header_declaration(sym.file_path, sym.kind, sym.language):
        return
    pairing = await declared_bodies(card.session, card.repo_id, [sym])
    if sym.symbol_id not in pairing:
        definition = await _definition_by_name(card, sym)
    elif definition := pairing[sym.symbol_id]:
        spec = card.query.exclude_spec
        definition = None if is_excluded(file_of_symbol(definition), spec) else symbol_identity(definition)
    if definition:
        docs["definition"] = definition


async def _definition_by_name(card: CardState, sym: Any) -> str | None:
    """The id of the one C/C++ source definition with the name of the header declaration *sym*,
    for an index from before its pairings were stored."""
    res = await card.session.execute(
        select(WikiSymbol.symbol_id, WikiSymbol.file_path, WikiSymbol.kind, WikiSymbol.language)
        .where(
            WikiSymbol.repository_id == card.repo_id,
            WikiSymbol.name == sym.name,
            WikiSymbol.parent_name.is_(None)
            if sym.parent_name is None
            else WikiSymbol.parent_name == sym.parent_name,
            WikiSymbol.language.in_(("c", "cpp")),
        )
        .order_by(WikiSymbol.file_path, WikiSymbol.symbol_id)
    )
    found = [
        symbol_id
        for symbol_id, path, kind, language in res.all()
        if kind == sym.kind
        and not is_header_declaration(path, kind, language)
        and not is_excluded(path, card.query.exclude_spec)
    ]
    # Several bodies (platform variants, same-named statics, overloads) are
    # not one definition; the candidates list already serves those. Ceiling:
    # a lone body of another overload links too; parameter types would tell.
    return symbol_identity(found[0]) if len(found) == 1 else None


async def _symbol_documentation(
    card: CardState, sym: Any, file_page: Page | None, docs: dict[str, Any]
) -> None:
    """The symbol's own page, else its entry on the file page, else nothing.

    A spotlight is the page written about this symbol; the file page is shared
    by every symbol in the file, so serving it whole repeats it per symbol.
    ``file_summary`` still names the file; its page is one file target away.
    """
    spotlight = await _spotlight_page(card, sym)
    if spotlight is not None:
        docs["documentation"] = spotlight.content
        return
    entry = _file_page_entry(file_page.content or "", sym.name) if file_page else None
    if entry:
        docs["documentation"] = entry


async def _spotlight_page(card: CardState, sym: Any) -> Page | None:
    """The spotlight page written for *sym*, if one was and *sym* owns it."""
    page = await get_page(
        card.session,
        card.repo_id,
        compute_page_id("symbol_spotlight", f"{sym.file_path}::{sym.name}"),
    )
    # A tombstoned spotlight was deselected or its file is gone; either way its
    # body is no longer this symbol's documentation.
    if page is None or page.freshness_status == TOMBSTONE:
        return None
    key = (sym.file_path, sym.name)
    owner = (await spotlight_owners(card.session, card.repo_id, {key})).get(key)
    start_line = getattr(sym, "start_line", None)
    if owner is not None and start_line is not None and owner.start_line != start_line:
        return None
    return page


_BULLET_SPAN_RE = re.compile(r"^(\s*)- `([^`]*)`")

# Where a rendered declaration stops naming itself: its parameters, type,
# value, generics or base list.
_DECLARATION_HEAD_END_RE = re.compile(r"[(:=<\[{]|\s(?:extends|implements)\s")
_IDENTIFIER_RE = re.compile(r"[\w$]+")


def _file_page_entry(content: str, name: str) -> str | None:
    """The file page's list entry for *name*, with its nested rows.

    Matches a bullet whose leading code span declares the symbol, as the file
    page's API list renders it. ``None`` when the page lists no such entry.
    """
    lines = content.splitlines()
    for start, line in enumerate(lines):
        match = _BULLET_SPAN_RE.match(line)
        if match is None or _declared_name(match.group(2)) != name:
            continue
        depth = len(match.group(1))
        end = start + 1
        while end < len(lines) and _nested_under(lines[end], depth):
            end += 1
        return "\n".join(lines[start:end])
    return None


def _declared_name(span: str) -> str | None:
    """The name a rendered declaration declares: the last word before its
    parameters, type or value (``def area(self)`` -> ``area``). A path
    (``src/app.py``) declares nothing."""
    if "/" in span:
        return None
    head = _DECLARATION_HEAD_END_RE.split(span, maxsplit=1)[0]
    words = _IDENTIFIER_RE.findall(head)
    return words[-1] if words else None


def _nested_under(line: str, depth: int) -> bool:
    """True when *line* is indented deeper than a bullet at *depth*."""
    stripped = line.lstrip()
    return bool(stripped) and len(line) - len(stripped) > depth


async def _symbol_user_files(
    card: CardState, sym: Any, sym_node_id: Any
) -> tuple[set[str], set[str], set[str]]:
    """Files that use the symbol, its same-file callers, and those of the two whose
    every use is a guess.

    Keyed on the symbol's node id (a ``calls`` edge targets ``path::Name``;
    the file path would answer "who imports the file"). A positive edge
    vocabulary, so an untyped edge never becomes a use. Sources fold to one
    row per file, unlike symbol-grained ``callers``.
    """
    res = await card.session.execute(
        select(
            GraphEdge.source_node_id,
            GraphNode.file_path,
            GraphEdge.confidence,
            GraphEdge.resolution_origin,
        )
        .outerjoin(
            GraphNode,
            (GraphNode.repository_id == GraphEdge.repository_id)
            & (GraphNode.node_id == GraphEdge.source_node_id),
        )
        .where(
            GraphEdge.repository_id == card.repo_id,
            GraphEdge.target_node_id == sym_node_id,
            GraphEdge.edge_type.in_(SYMBOL_USE_EDGE_TYPES),
        )
    )
    # An id the graph no longer holds still names its file, so fall back to
    # the path half rather than dropping a real user.
    user_files: set[str] = set()
    known: set[str] = set()
    # A same-file caller is a real use, but naming the file already being read
    # spends a capped row; ``callers`` has it at symbol grain. Counted first,
    # by the confidence floor include=["callers"] serves (a recursive call is
    # not a user), so an empty list can say so.
    same_file_users: set[str] = set()
    for source_node_id, file_path, confidence, origin in res.all():
        if not supports_claim(origin, source_node_id):
            continue
        path = file_path or file_of_symbol(source_node_id)
        user_files.add(path)
        if not is_guess(origin, source_node_id):
            known |= {path, source_node_id}
        if (
            path == sym.file_path
            and source_node_id != sym_node_id
            and (confidence or 0) >= _MIN_CALL_CONFIDENCE
        ):
            same_file_users.add(source_node_id)
    return user_files, same_file_users, (user_files | same_file_users) - known


async def _file_ranks(card: CardState, user_files: set[str]) -> dict[str, float]:
    """PageRank per file, 0.0 when the graph has no node for it.

    Looked up by path, not joined: a using symbol whose node is missing has
    no file to join through and would rank 0.0. Chunked because this binds
    one parameter per file.
    """
    best_rank: dict[str, float] = {p: 0.0 for p in user_files}
    ordered = sorted(user_files)
    for start in range(0, len(ordered), _RANK_LOOKUP_CHUNK):
        rank_rows = await card.session.execute(
            select(GraphNode.node_id, GraphNode.pagerank).where(
                GraphNode.repository_id == card.repo_id,
                GraphNode.node_id.in_(ordered[start : start + _RANK_LOOKUP_CHUNK]),
            )
        )
        for node_id, pagerank in rank_rows.all():
            best_rank[node_id] = float(pagerank or 0.0)
    return best_rank


async def _symbol_used_by(card: CardState, sym: Any, docs: dict[str, Any]) -> None:
    """Files that use the symbol. The cap drops rows silently, so which survive
    matters: rank by source-file PageRank, path breaking ties, guesses last.
    ``used_by_guessed`` counts the served files at the end whose every use is a guess."""
    sym_node_id = getattr(sym, "symbol_id", None) or getattr(sym, "node_id", None)
    user_files, same_file_users, guessed = await _symbol_user_files(card, sym, sym_node_id)
    user_files.discard(sym.file_path)
    # Before exclusion: an excluded user elsewhere is still a user.
    other_file_users = bool(user_files)
    best_rank = await _file_ranks(card, user_files)
    used_by = filter_path_list(
        # A guess after every known user, so the cap drops guesses first.
        sorted(best_rank, key=lambda p: (p in guessed, -best_rank[p], p)),
        card.query.exclude_spec,
    )
    target = card.target
    cap_collection(
        docs,
        "used_by",
        used_by,
        _MAX_USED_BY,
        card.query.collector,
        label=f"{target} :: docs.used_by beyond cap={_MAX_USED_BY}",
    )
    if last := sum(p in guessed for p in docs.get("used_by") or ()):
        docs["used_by_guessed"] = last
    # No users found says nothing on its own until the reader knows how much
    # of this language's call graph the resolver actually bound. Same-file
    # users make the zero a fact about other files instead.
    if not docs.get("used_by") and same_file_users and not other_file_users:
        node = await get_graph_node(card.session, card.repo_id, sym_node_id)
        undecided = (
            await open_callers(card.session, card.repo_id, node, same_file_users) if node else 0
        )
        docs["used_by_basis"] = same_file_basis(
            len(same_file_users), len(same_file_users & guessed), undecided
        )
    elif not docs.get("used_by"):
        docs["used_by_basis"] = await call_resolution_basis(
            card.session,
            card.repo_id,
            getattr(sym, "language", None),
            cache_key=index_state_key(card.query.repository),
        )


_DOCS_BY_TYPE = {"file": _file_docs, "module": _module_docs, "symbol": _symbol_docs}

#: The card after identity, in wire (JSON key) order: each section adds its
#: keys after the ones before it.
_CARD_SECTIONS: tuple[CardSection, ...] = (
    _parent_page_section,
    _docs_section,
    files_section,
    _triage_section,
    _ownership_section,
    _last_change_section,
    _changes_section,
    _decisions_section,
    _freshness_section,
    _kg_section,
    _call_graph_section,
    _references_section,
    _metrics_section,
    _community_section,
    _health_section,
    _doc_drift_section,
    _skeleton_section,
)
