"""get_context ``skeleton`` block: a body-elided rendering of one file."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.persistence.models import GraphNode, Repository
from repowise.server.mcp_server._budget import DEFAULT_RESPONSE_CHARS
from repowise.server.mcp_server._helpers import no_source_field, serves_no_source

#: Same threshold get_symbol uses to outline a container instead of inlining it.
_FOCUS_CONTAINER_MAX_CHARS = DEFAULT_RESPONSE_CHARS // 2

#: Symbols a default (smart) skeleton renders, the highest-PageRank first. A
#: file past it served ~16 KB of signatures that agents then Read anyway; the
#: rest fold into the elided ranges and ``include=["skeleton+"]`` lists them all.
SKELETON_MAX_SYMBOLS = 20

#: Roughly what the ``more`` line costs, so a cap that saves less is not applied.
_MORE_CHARS = 160

#: The elision marker ``build_skeleton`` writes for a folded run of lines.
_FOLD_RE = re.compile(r"^[ \t]*\.\.\. \d+ lines \((\d+)-(\d+)\)$", re.M)


def _extracted_document_outline(source: str, file_path: str) -> dict[str, Any]:
    """A heading outline for an extracted document without source lines."""
    from repowise.core.distill.budget import estimate_tokens

    lines = [line.removesuffix("\r") for line in source.split("\n")]
    outline_headings: list[dict[str, Any]] = []
    text_lines: list[str] = []
    fence = ""
    for line in lines:
        stripped = line.strip()
        if fence:
            if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
                fence = ""
            continue
        if stripped.startswith("```") or stripped.startswith("~~~"):
            fence = stripped[:3]
            continue
        m_head = re.match(r"^(#{1,6})\s+(.+?)(?:\s+#+)?$", stripped)
        if m_head:
            lvl = len(m_head.group(1))
            title = m_head.group(2).strip()
            outline_headings.append({"level": lvl, "title": title})
            text_lines.append(f"{'#' * lvl} {title}")
    text = "\n".join(text_lines) if text_lines else source[:500]
    full_tokens = estimate_tokens(source)
    tokens = estimate_tokens(text)
    return {
        "mode": "outline",
        "outline": outline_headings,
        "tokens": tokens,
        "full_tokens": full_tokens,
        "pct_of_full": round(100 * tokens / max(1, full_tokens), 1),
        "text": text,
        "verified": True,
        "note": f"Extracted document outline for {file_path}.",
    }


def _document_outline(source: str, file_path: str) -> dict[str, Any] | None:
    """A document over the skeleton budget as its headings with line numbers.

    ``None`` for a code file, a document within the budget (served whole), or
    one without headings.
    """
    from repowise.core.distill.budget import estimate_tokens
    from repowise.core.distill.skeleton import DEFAULT_TOKEN_BUDGET
    from repowise.server.mcp_server.tool_context.preview import heading_rows

    full_tokens = estimate_tokens(source)
    rows = heading_rows(source, file_path) if full_tokens > DEFAULT_TOKEN_BUDGET else None
    if not rows:
        return None
    text = "\n".join(f"{n}: {title}" for n, title in rows)
    tokens = estimate_tokens(text)
    return {
        "mode": "outline",
        "tokens": tokens,
        "full_tokens": full_tokens,
        "pct_of_full": round(100 * tokens / full_tokens, 1),
        "text": text,
        "verified": True,
        "note": (
            "Document over the skeleton budget: its headings with line numbers. "
            f"Read a section as {file_path}:<start>-<end>."
        ),
    }


async def _resolve_skeleton(
    session: AsyncSession,
    repository: Repository,
    target: str,
    target_type: str | None,
    result_data: dict[str, Any],
    *,
    repo_root: Any = None,
    mode: str = "smart",
) -> None:
    """Resolve ``include=["skeleton"]`` — a body-elided rendering of one file.

    Slices the on-disk source on the line bounds persisted at index time
    (zero parsing), keeping every signature and the bodies of the
    highest-PageRank symbols under a token budget. ``include=["skeleton+"]``
    passes ``mode="plus"``: all non-function code kept, every function and
    method body elided. A ``file.py::Symbol`` target renders its file with
    that symbol's whole body and every other symbol as its signature.
    """
    # A "file.py::Symbol" target renders the file defining the symbol; other
    # non-file targets have no file to render.
    is_symbol_target = "::" in target
    file_target = target.split("::", 1)[0] if is_symbol_target else target
    if not is_symbol_target and target_type != "file":
        result_data["skeleton"] = {"error": "skeleton requires a file target; pass the file path."}
        return
    if serves_no_source():
        result_data["skeleton"] = no_source_field(file_target)
        return
    if not repo_root:
        result_data["skeleton"] = {"error": "MCP server has no repo path configured."}
        return

    from pathlib import Path

    from repowise.core.distill.skeleton import SkeletonSymbol
    from repowise.core.persistence.models import WikiSymbol
    from repowise.core.private_paths import servable_path
    from repowise.server.mcp_server._symbol_lookup import symbol_id_variants

    repo_id = repository.id
    res = await session.execute(
        select(WikiSymbol).where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.file_path == file_target,
        )
    )
    rows = list(res.scalars().all())

    # Symbol-node PageRank is the importance signal for smart body retention.
    pr_res = await session.execute(
        select(GraphNode.name, GraphNode.pagerank).where(
            GraphNode.repository_id == repo_id,
            GraphNode.node_type == "symbol",
            GraphNode.file_path == file_target,
        )
    )
    pagerank = {name: pr or 0.0 for name, pr in pr_res.all() if name}

    repo_path = Path(str(repo_root))
    abs_path = servable_path(repo_path, file_target)
    if abs_path is None:
        result_data["skeleton"] = {"error": "Source file is not one this server reads."}
        return
    try:
        from repowise.core.ingestion.document_extractors import is_extracted_document

        if is_extracted_document(repo_path / file_target):
            from repowise.core.ingestion.source_reader import read_source

            raw = read_source(repo_path, file_target, allow_extracted=True)
            if raw is None:
                result_data["skeleton"] = {
                    "error": "Source file could not be read; it may have moved since indexing."
                }
                return
            source = raw.decode("utf-8", errors="replace")
            result_data["skeleton"] = _extracted_document_outline(source, file_target)
            return
        source = abs_path.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        result_data["skeleton"] = {
            "error": "Source file could not be read; it may have moved since indexing."
        }
        return

    # The skeleton claims ``verified: True``, so each stored bound is checked
    # against the live source first; a symbol that cannot be re-located is
    # dropped rather than rendering the wrong lines.
    from repowise.server.mcp_server._verify import verify_bounds

    focus_ids = set(symbol_id_variants(target)) if is_symbol_target else set()
    source_lines = source.splitlines()
    symbols = []
    target_span: tuple[int, int] | None = None
    for r in rows:
        check = await verify_bounds(r, source)
        if check.approximate:
            continue
        focus = r.symbol_id in focus_ids
        if focus:
            target_span = (check.start_line, check.end_line)
        if focus and r.kind not in ("function", "method"):
            # Ceiling: a container body over the get_symbol outline threshold is
            # not inlined; the ranked skeleton shows its methods as signatures.
            span = source_lines[check.start_line - 1 : check.end_line]
            focus = sum(len(ln) + 1 for ln in span) <= _FOCUS_CONTAINER_MAX_CHARS
        symbols.append(
            SkeletonSymbol(
                name=r.name,
                kind=r.kind,
                start_line=check.start_line,
                end_line=check.end_line,
                signature=r.signature,
                importance=pagerank.get(r.name, 0.0),
                focus=focus,
            )
        )
    result, shown, listed = _render(
        source, symbols, mode=mode, hotspot=bool(result_data.get("hotspot"))
    )
    hidden = listed - len(shown)
    if result.mode == "raw" and (outline := _document_outline(source, file_target)):
        result_data["skeleton"] = outline
        return
    result_data["skeleton"] = {
        "mode": result.mode,
        "tokens": result.skeleton_tokens,
        "full_tokens": result.full_tokens,
        "pct_of_full": round(result.pct_of_full, 1),
        "bodies_kept": list(result.bodies_kept),
        "text": result.text,
        # The skeleton is rendered from the live source file read above —
        # its text is fresh by construction. Part of the trust contract:
        # a verified response never needs a follow-up Read.
        "verified": True,
    }
    focused = any(sym.focus for sym in symbols)
    if is_symbol_target:
        name = target.split("::", 1)[1]
        result_data["skeleton"]["of_file"] = file_target
        if focused:
            result_data["skeleton"]["symbol_hint"] = (
                f"Skeleton of the file defining '{name}': its full body, every "
                "other symbol as its signature."
            )
        else:
            # No row for the symbol passed the bounds check, or it is a container
            # over the ceiling, so its body is not guaranteed here. A located one
            # is a range to read; an unlocated one still needs the lookup.
            where = (
                f"read {file_target}:{target_span[0]}-{target_span[1]}"
                if target_span
                else f"call get_symbol('{target}')"
            )
            result_data["skeleton"]["symbol_hint"] = (
                f"Skeleton of the file defining '{name}'. For that symbol's full body {where}."
            )
    if result.mode == "raw":
        result_data["skeleton"]["note"] = (
            "No usable symbol bounds for this file — returned source as-is."
        )
    elif result.pct_of_full > 40.0 and not focused:
        # A focused skeleton is not "mostly full": it is the symbol plus a file map.
        result_data["skeleton"]["mostly_full"] = True
        result_data["skeleton"]["note"] = (
            f"Skeleton is {round(result.pct_of_full, 1)}% of the full file."
        )
    if hidden > 0:
        result_data["skeleton"]["more"] = (
            f"{len(shown)} of {listed} symbols, by PageRank then file order; the other "
            f'{hidden} sit in the elided ranges. include=["skeleton+"] keeps every line '
            "outside function bodies."
        )
    if fold := _FOLD_RE.search(result.text):
        result_data["skeleton"]["fold_hint"] = (
            f"Read {file_target}:{fold[1]}-{fold[2]} for the '({fold[1]}-{fold[2]})' fold; "
            "every fold reads the same way."
        )


def _render(source: str, symbols: list[Any], *, mode: str, hotspot: bool) -> tuple[Any, list, int]:
    """The skeleton to serve, the symbols it renders, and how many it could list.

    Only smart is capped (skeleton+ is the explicit ask for more). A capped file
    is a map with line ranges, read by range afterwards, so it keeps no bodies:
    the body budget would refill the room the cap freed. A focus body stays.
    """
    from repowise.core.distill.skeleton import build_skeleton

    result = build_skeleton(source, symbols, mode=mode, hotspot=hotspot)
    if mode != "smart":
        return result, symbols, len(symbols)
    shown, listed = _top_symbols(symbols, len(source.splitlines()))
    if listed <= len(shown):
        return result, shown, listed
    capped = build_skeleton(source, shown, mode=mode, hotspot=hotspot, token_budget=0)
    # Short runs between picks render verbatim, so tiny symbols can show anyway:
    # cap only when it is the smaller reply, ``more`` line included.
    if len(capped.text) + _MORE_CHARS < len(result.text):
        return capped, shown, listed
    return result, symbols, len(symbols)


def _top_symbols(symbols: list[Any], total_lines: int) -> tuple[list[Any], int]:
    """The symbols a default skeleton renders, and how many it could list.

    At most ``SKELETON_MAX_SYMBOLS``: the focus symbol first, then PageRank,
    ties (no graph rank) in file order. A pick brings the containers holding
    it, inside the same limit, so a method never renders without its class
    line. Rows ``build_skeleton`` would drop (synthetic module nodes, bounds
    past the end) are not counted.
    """
    listable = [
        s
        for s in symbols
        if s.name != "__module__" and s.kind != "module" and 1 <= s.start_line <= total_lines
    ]
    if len(listable) <= SKELETON_MAX_SYMBOLS:
        return symbols, len(listable)
    ranked = sorted(listable, key=lambda s: (not s.focus, -s.importance, s.start_line))
    picked: list[Any] = []
    for sym in ranked:
        needed = [sym] + [
            h
            for h in listable
            if h.start_line < sym.start_line and sym.end_line <= h.end_line and h not in picked
        ]
        if sym in picked or len(picked) + len(needed) > SKELETON_MAX_SYMBOLS:
            continue
        picked += needed
        if len(picked) == SKELETON_MAX_SYMBOLS:
            break
    return picked, len(listable)
