"""Code excerpts for a module page prompt, so the model reads code, not only paths.

Candidates are the Public API first, then each file's public or documented
top-level symbols by file PageRank, at most ``per_file`` per file (three by
default), the ones most called and most on traced flows first. Each file with
candidates costs one line of signatures, reserved first (up to half the
budget); bodies (signature, docstring and code, up to 60 lines) get the rest,
so bodies are what a tight budget drops first. A file whose symbols got no
body keeps its line while the budget lasts.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple

from repowise.core.analysis.health.duplication import DuplicationLimits, looks_minified
from repowise.core.ingestion.symbol_identity import file_of_symbol

from .evidence import EvidenceSelection, select_symbol_evidence
from .token_budget import estimate_tokens, items_within_budget

_PER_FILE = 3
_MAX_LINES = 60
# Names listed for one file, and tokens for all files, of the symbols shown neither way.
_MAX_UNSHOWN_NAMES = 12
_UNSHOWN_TOKENS = 500


def _symbol(parsed: Mapping[str, Any], path: str, symbol_id: str) -> Any | None:
    pf = parsed.get(path)
    # An overload's implementation shares its declarations' id; serve the implementation.
    hits = [s for s in (pf.symbols if pf else ()) if s.id == symbol_id]
    return min(hits, key=lambda s: s.is_declaration, default=None)


def excerpt_candidates(
    public_api: Sequence[dict],
    parsed: Mapping[str, Any],
    ranked_paths: Sequence[str],
    weight: Mapping[str, int] | None = None,
    per_file: int = _PER_FILE,
) -> list[Any]:
    """Symbols to excerpt, best first: the Public API, then ranked files' symbols.

    Within a file, *weight* (symbol id to how much other code runs through it)
    orders the symbols, heaviest first; file order breaks ties.
    """
    out: list[Any] = []
    seen: set[str] = set()
    for e in public_api:
        sym = _symbol(parsed, e["file"], e["id"]) if e.get("id") else None
        if sym is not None and sym.id not in seen:
            out.append(sym)
            seen.add(sym.id)
    for path in ranked_paths:
        room = per_file - sum(1 for s in out if file_of_symbol(s.id) == path)
        for s in _by_weight(_worth_excerpting(parsed.get(path)), weight):
            if room <= 0:
                break
            if s.id in seen:
                continue
            out.append(_symbol(parsed, path, s.id))
            seen.add(s.id)
            room -= 1
    return out


def _worth_excerpting(pf: Any) -> list[Any]:
    """A file's top-level symbols that are public or documented, in file order."""
    symbols = pf.symbols if pf is not None else ()
    return [
        s for s in symbols if s.parent_name is None and (s.visibility == "public" or s.docstring)
    ]


def _by_weight(symbols: list[Any], weight: Mapping[str, int] | None) -> list[Any]:
    if not weight:
        return symbols
    return sorted(symbols, key=lambda s: -weight.get(s.id, 0))  # stable: file order on ties


class ModuleExcerpts(NamedTuple):
    """The code a module page reads, and what the same files hold beyond it."""

    selection: EvidenceSelection
    #: One line of signatures per file left without a body.
    declared: list[str]
    #: ``{"file", "names"}``: symbols of those files shown neither way.
    unshown: list[dict]
    #: How many more files have such symbols, past the budget.
    unshown_omitted: int


def _is_packed(symbol: Any, source: bytes | None, limits: DuplicationLimits) -> bool:
    """Whether a symbol's body is minified code: thousands of characters nobody reads.

    Both the file and the body have to look it, so a hand-written file with one
    long line keeps its code.
    """
    if not source or not looks_minified(source.rstrip(), limits):
        return False
    end = min(symbol.end_line, symbol.start_line + _MAX_LINES - 1)
    return looks_minified(b"\n".join(source.split(b"\n")[symbol.start_line - 1 : end]), limits)


def _cut_members(pf: Any, selection: EvidenceSelection) -> list[Any]:
    """Members of a class whose excerpt stops before them, in file order."""
    last_line = {
        item.symbol: item.end_line
        for item in selection.included
        if item.truncated and item.path == pf.file_info.path
    }
    classes = {s.name: last_line[s.id] for s in pf.symbols if s.id in last_line}
    return [
        s
        for s in pf.symbols
        if s.parent_name in classes
        and s.start_line > classes[s.parent_name]
        and (s.visibility == "public" or s.docstring)
    ]


def _unshown(
    parsed: Mapping[str, Any],
    shown: Mapping[str, set[str]],
    listed: Collection[str],
    selection: EvidenceSelection,
) -> tuple[list[dict], int]:
    """The symbols of each shown file that got neither a body nor a signature, by name.

    Without them a reader takes the few symbols shown for the whole file.
    *listed* holds the ids the page's Public API names already.
    """
    rows = []
    for path, ids in shown.items():
        pf = parsed.get(path)
        if pf is None:
            continue
        rest = [
            s
            for s in _worth_excerpting(pf) + _cut_members(pf, selection)
            if s.id not in ids and s.id not in listed
        ]
        names = list(dict.fromkeys(s.name for s in rest))
        if names:
            more = len(names) - _MAX_UNSHOWN_NAMES
            listing = ", ".join(names[:_MAX_UNSHOWN_NAMES])
            rows.append({"file": path, "names": listing + (f" and {more} more" if more > 0 else "")})
    kept, _ = items_within_budget(rows, 0, _UNSHOWN_TOKENS, lambda r: estimate_tokens(str(r)))
    return kept, len(rows) - len(kept)


def _declared_line(path: str, symbols: list[Any]) -> str:
    sigs = "; ".join(" ".join((s.signature or s.name).split()) for s in symbols[:_PER_FILE])
    return f"`{path}`: `` {sigs} ``"


def module_excerpts(
    public_api: Sequence[dict],
    parsed: Mapping[str, Any],
    ranked_paths: Sequence[str],
    source_map: Mapping[str, bytes],
    budget: int,
    weight: Mapping[str, int] | None = None,
    per_file: int = _PER_FILE,
    listed: Collection[str] = (),
) -> ModuleExcerpts:
    """Code excerpts, one-line declarations for the files left without one, and the rest by name."""
    candidates = excerpt_candidates(public_api, parsed, ranked_paths, weight, per_file)
    by_file: dict[str, list[Any]] = {}
    for s in candidates:
        by_file.setdefault(file_of_symbol(s.id), []).append(s)
    limits = DuplicationLimits()
    packed = {s.id for s in candidates if _is_packed(s, source_map.get(file_of_symbol(s.id)), limits)}
    readable = {p: [s for s in syms if s.id not in packed] for p, syms in by_file.items()}
    lines = {
        path: _declared_line(path, syms) if syms else f"`{path}`: minified, code not shown"
        for path, syms in readable.items()
    }
    # Signatures outrank bodies, but claim at most half so central files still show code.
    _, reserved = items_within_budget(lines.values(), 0, budget // 2, estimate_tokens)
    body_budget = budget - reserved
    selection = select_symbol_evidence(
        source_map,
        [s.id for s in candidates if s.id not in packed],
        [parsed[p] for p in by_file if p in parsed],
        token_budget=body_budget,
        max_lines=_MAX_LINES,
    )
    excerpted = {item.path for item in selection.included}
    leftover = {path: line for path, line in lines.items() if path not in excerpted}
    kept, _ = items_within_budget(
        leftover.values(), selection.estimated_tokens, budget, estimate_tokens
    )
    shown: dict[str, set[str]] = {}
    for item in selection.included:
        shown.setdefault(item.path, set()).add(item.symbol or "")
    for path in list(leftover)[: len(kept)]:
        if readable[path]:
            shown[path] = {s.id for s in readable[path][:_PER_FILE]}
    return ModuleExcerpts(selection, kept, *_unshown(parsed, shown, listed, selection))
