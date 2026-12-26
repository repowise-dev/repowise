"""Call order for "what happens when" questions in ``get_answer``.

A sequence question ("what happens when a user runs X", "walk me through Y",
"step by step") is answered by one entry function and the calls it makes, in
order. Retrieval lands near that function but ranks files by vocabulary, so a
file that merely says "step" or "order" can take the top slot and the answer
guesses the sequence.

This stage picks the entry among the functions defined in the retrieved files:
the one whose name carries the question's rarest words (a word most candidates
share says little), preferring the one that calls the other matches (it is
upstream of them) and then the one with the most calls. Its callees come from the call graph in call-site order, one level deep
plus the steps of its heaviest callees, and reach synthesis as a call-order
line. The entry's file leads the hits and the files of its heaviest callees
join them, so the prose and the bodies behind each step are both served.
"""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select

from repowise.core.analysis.execution_graph import (
    is_excluded_execution_path,
    is_walkable_execution_edge,
)
from repowise.core.ingestion.models import EXECUTION_EDGE_TYPES
from repowise.core.ingestion.resolution_basis import GUESS_PHRASE, is_guess
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.core.persistence.models import GraphEdge, GraphNode, Page
from repowise.server._test_flags import FileTestFlags
from repowise.server.mcp_server._answer_pipeline import is_subsystem_query
from repowise.server.mcp_server._graph_files import graph_file_tests
from repowise.server.mcp_server._helpers import edge_is_excluded, is_excluded, node_is_excluded
from repowise.server.mcp_server._page_paths import FILE_ROW_TYPES
from repowise.server.mcp_server._query_terms import content_terms
from repowise.server.mcp_server.tool_search_symbols import _tokens

_SEQUENCE_RE = re.compile(
    r"\bwhat happens\b|\bstep[- ]by[- ]step\b|\bwalk (?:me )?through\b"
    r"|\bin (?:what|which) order\b|\bsequence of\b|\bcall (?:chain|path|sequence|order)\b"
    r"|\bend[- ]to[- ]end\b|\blifecycle of\b",
    re.IGNORECASE,
)

# Words that describe the question's shape, never the code it asks about.
_SHAPE_WORDS = frozenset(
    {
        "happen",
        "happens",
        "step",
        "steps",
        "walk",
        "order",
        "sequence",
        "call",
        "calls",
        "called",
        "function",
        "functions",
        "flow",
        "lifecycle",
        "end",
        "user",
        "users",
    }
)
# A span the question quotes as code (`tool serve`) names the thing asked about.
_QUOTED_RE = re.compile("`([^`]+)`")

_ENTRY_KINDS = ("function", "method", "constructor")
_SEED_HITS = 8  # retrieved files the entry is looked for in
_MIN_CALLS = 2  # an entry that calls fewer has no sequence to tell
_MAX_STEPS = 10  # direct callees named, heaviest kept, then shown in call order
_EXPAND_STEPS = 2  # heaviest callees whose own steps are named too
_MAX_SUBSTEPS = 6
_MAX_INJECT = 2  # callee files placed right under the entry
_RANK_STEP = 0.01  # keeps the placed files in order without opening a dominance gap

_WALK_RE = re.compile(r"\bwalk (?:me )?through\b", re.IGNORECASE)

# "What happens if X fails" asks about a failure path, which the happy-path
# call order would answer wrongly.
_NO_LINE = 1 << 30  # a call edge that recorded no call line sorts last
_FAILURE_RE = re.compile(
    r"\bwhat happens (?:if|when)\b.*\b(?:fails?|failed|errors?|raises?|throws?|crash(?:es)?"
    r"|times? out|timeouts?|is missing|missing|goes down|is down|breaks?)\b",
    re.IGNORECASE,
)


def is_sequence_question(question: str) -> bool:
    """True when the question asks what happens, in order, on the normal path.

    A subsystem overview ("walk me through the architecture of X") belongs to
    the parent-page stage, and a failure question to the failure path.
    """
    if not question or not _SEQUENCE_RE.search(question):
        return False
    # "Walk me through" alone reads as an overview to the parent-page stage; a
    # question is an overview here only when something else says so too.
    overview = is_subsystem_query(_WALK_RE.sub(" ", question))
    return not _FAILURE_RE.search(question) and not overview


def _question_words(question: str) -> dict[str, float]:
    """Content words of the question, those it quotes as code counting double."""
    quoted = {w for span in _QUOTED_RE.findall(question) for w in _tokens(span)}
    words: dict[str, float] = {}
    for term in content_terms(question, max_terms=16):
        for word in _tokens(term):
            if word not in _SHAPE_WORDS and len(word) >= 3:
                words[word] = 2.0 if word in quoted else 1.0
    return words


def _word_weights(names: list[str], words: dict[str, float]) -> dict[str, float]:
    """A question word's weight, divided by how many candidate names carry it.

    A word many names share says little about which one the question means;
    the named thing is usually rare among them.
    """
    counts = {w: sum(1 for name in names if w in _tokens(name)) for w in words}
    return {w: words[w] / n for w, n in counts.items() if n}


def _name_score(name: str, weights: dict[str, float]) -> float:
    tokens = _tokens(name)
    return sum(weight for word, weight in weights.items() if word in tokens)


async def _callees(
    session: Any,
    repo_id: str,
    sources: list[str],
    exclude_spec: Any = None,
    guessed: set[tuple[str, str]] | None = None,
) -> dict[str, list[tuple[int, str]]]:
    """``{source: [(first call line, target), ...]}`` over walkable execution edges."""
    return await _calls(
        session, repo_id, sources, upstream=False, exclude_spec=exclude_spec, guessed=guessed
    )


async def _callers(
    session: Any,
    repo_id: str,
    targets: list[str],
    exclude_spec: Any = None,
    guessed: set[tuple[str, str]] | None = None,
) -> dict[str, list[tuple[int, str]]]:
    """``{target: [(first call line in the caller, caller), ...]}``, as :func:`_callees`."""
    return await _calls(
        session, repo_id, targets, upstream=True, exclude_spec=exclude_spec, guessed=guessed
    )


async def _calls(
    session: Any,
    repo_id: str,
    nodes: list[str],
    *,
    upstream: bool,
    exclude_spec: Any = None,
    guessed: set[tuple[str, str]] | None = None,
) -> dict[str, list[tuple[int, str]]]:
    """Walkable execution edges out of (or into) *nodes*.

    An edge with an end in a file the user excluded is dropped here, so no
    step, substep, fan-out count or route hop is ever built from one.
    *guessed*, when given, gets the ``(caller, callee)`` pairs only a guess joins.
    """
    if not nodes:
        return {}
    flags = await graph_file_tests(session, repo_id)
    keyed = GraphEdge.target_node_id if upstream else GraphEdge.source_node_id
    res = await session.execute(
        select(
            GraphEdge.source_node_id,
            GraphEdge.target_node_id,
            GraphEdge.edge_type,
            GraphEdge.resolution_origin,
            GraphEdge.confidence,
            GraphEdge.call_lines_json,
        ).where(
            GraphEdge.repository_id == repo_id,
            keyed.in_(nodes),
            GraphEdge.edge_type.in_(sorted(EXECUTION_EDGE_TYPES)),
        )
    )
    out: dict[str, dict[str, int]] = {}
    known: set[tuple[str, str]] = set()
    for src, tgt, etype, origin, conf, lines_json in res.all():
        pair = (src, tgt)
        if edge_is_excluded(src, tgt, exclude_spec):
            continue
        if upstream:
            src, tgt = tgt, src
        if not tgt or tgt == src:
            continue
        path = file_of_symbol(tgt)
        if is_excluded_execution_path(path, is_test=flags.get(path)):
            continue
        if not is_walkable_execution_edge(etype, origin, conf):
            continue
        if not is_guess(origin, pair[0]):
            known.add(pair)
        elif guessed is not None:
            guessed.add(pair)
        try:
            lines = [int(n) for n in json.loads(lines_json or "[]")]
        except (TypeError, ValueError):
            lines = []
        first = min(lines) if lines else _NO_LINE
        seen = out.setdefault(src, {})
        seen[tgt] = min(first, seen.get(tgt, first))
    if guessed is not None:
        guessed -= known
    return {
        src: sorted((line, tgt) for tgt, line in targets.items()) for src, targets in out.items()
    }


async def _fanout(
    session: Any, repo_id: str, node_ids: list[str], exclude_spec: Any = None
) -> dict[str, int]:
    """Walkable calls per node: the same edges the trace would show."""
    calls = await _callees(session, repo_id, node_ids, exclude_spec)
    return {node: len(targets) for node, targets in calls.items()}


def _leaf(node_id: str) -> str:
    return node_id.rsplit("::", 1)[-1]


def _heaviest_in_order(calls: list[tuple[int, str]], fanout: dict[str, int], cap: int) -> list[str]:
    """The *cap* callees with the most calls of their own, returned in call order."""
    ranked = sorted(calls, key=lambda c: (-fanout.get(c[1], 0), c[0]))[:cap]
    return [tgt for _line, tgt in sorted(ranked)]


async def _choose_entry(
    session: Any,
    repo_id: str,
    seed_files: list[str],
    words: dict[str, float],
    exclude_spec: Any = None,
    guessed: set[tuple[str, str]] | None = None,
) -> tuple[str, dict[str, list[tuple[int, str]]]] | None:
    res = await session.execute(
        select(GraphNode.node_id, GraphNode.name, GraphNode.file_path).where(
            GraphNode.repository_id == repo_id,
            GraphNode.file_path.in_(seed_files),
            GraphNode.node_type == "symbol",
            GraphNode.kind.in_(_ENTRY_KINDS),
            GraphNode.is_test.is_(False),
        )
    )
    rows = [(node_id, name or "", path) for node_id, name, path in res.all()]
    weights = _word_weights([name for _id, name, _path in rows], words)
    file_rank = {path: i for i, path in enumerate(seed_files)}
    matches = {
        node_id: (score, file_rank.get(path, len(seed_files)))
        for node_id, name, path in rows
        if (score := _name_score(name, weights))
    }
    if not matches:
        return None
    calls = await _callees(session, repo_id, sorted(matches), exclude_spec, guessed)

    def rank(node_id: str) -> tuple:
        score, file_pos = matches[node_id]
        own = calls.get(node_id, [])
        upstream = sum(1 for _line, tgt in own if tgt in matches)
        return (-score, -upstream, -len(own), file_pos, node_id)

    entry = min(matches, key=rank)
    if len(calls.get(entry, [])) < _MIN_CALLS:
        return None
    return entry, calls


def _guess_note(caller: str, callee: str, guessed: set[tuple[str, str]]) -> str:
    return f" ({GUESS_PHRASE})" if (caller, callee) in guessed else ""


def _label(node_id: str) -> str:
    return f"{_leaf(node_id)} ({file_of_symbol(node_id)})"


async def expand_via_entry_trace(
    session: Any, repo_id: str, hits: list[dict], question: str, exclude_spec: Any = None
) -> tuple[list[dict], list[list[str]]]:
    """Lead with the entry a sequence question names and serve its call order.

    No-op (``hits`` unchanged, ``[]``) unless the question is sequence-shaped
    and an entry with at least ``_MIN_CALLS`` calls is found in the retrieved
    files. Returns the hits and ``[[entry, step, ...]]`` for ``flow_path``.
    """
    if not hits or not is_sequence_question(question):
        return hits, []
    words = _question_words(question)
    seed_files: list[str] = []
    for h in hits[:_SEED_HITS]:
        path = file_of_symbol(h.get("target_path") or "")
        if path and path not in seed_files and not is_excluded(path, exclude_spec):
            seed_files.append(path)
    if not words or not seed_files:
        return hits, []

    guessed: set[tuple[str, str]] = set()
    chosen = await _choose_entry(session, repo_id, seed_files, words, exclude_spec, guessed)
    if chosen is None:
        return hits, []
    entry, calls = chosen

    direct = calls[entry]
    fanout = await _fanout(session, repo_id, [tgt for _line, tgt in direct], exclude_spec)
    steps = _heaviest_in_order(direct, fanout, _MAX_STEPS)
    heavy = sorted(steps, key=lambda s: -fanout.get(s, 0))[:_EXPAND_STEPS]
    heavy = [s for s in heavy if fanout.get(s, 0) >= _MIN_CALLS]
    sub_calls = await _callees(session, repo_id, heavy, exclude_spec, guessed)
    sub_fanout = await _fanout(
        session, repo_id, [tgt for s in heavy for _line, tgt in sub_calls.get(s, [])], exclude_spec
    )

    parts = []
    for step in steps:
        label = _label(step) + _guess_note(entry, step, guessed)
        subs = _heaviest_in_order(sub_calls.get(step, []), sub_fanout, _MAX_SUBSTEPS)
        if subs:
            called = ", ".join(_leaf(s) + _guess_note(step, s, guessed) for s in subs)
            label += f" [calls, in order: {called}]"
        parts.append(label)
    sequence = (
        f"Calls made by {_label(entry)}, in source order (a call may sit on a branch "
        "that does not always run): " + " -> ".join(parts)
    )

    entry_file = file_of_symbol(entry)
    inject = []
    for step in heavy:
        path = file_of_symbol(step)
        if path != entry_file and path not in inject and not is_excluded(path, exclude_spec):
            inject.append(path)
    inject = inject[:_MAX_INJECT]

    hits = await _place_files(session, repo_id, hits, entry_file, inject)
    entry_hit = next((h for h in hits if h.get("target_path") == entry_file), None)
    if entry_hit is None:
        # No readable page for the entry: nothing to carry the order to synthesis.
        return hits, []
    entry_hit["_call_sequence"] = sequence
    return hits, [[entry, *(step + _guess_note(entry, step, guessed) for step in steps)]]


async def _place_files(
    session: Any, repo_id: str, hits: list[dict], entry_file: str, inject: list[str]
) -> list[dict]:
    """The entry's file first, then the callee files, then everything else."""
    top = max((h.get("score", 0.0) for h in hits), default=0.0)
    wanted: dict[str, float] = {}
    for i, path in enumerate([entry_file, *inject]):
        wanted.setdefault(path, top + _RANK_STEP * (len(inject) + 1 - i))
    by_path = {h.get("target_path"): h for h in hits if h.get("page_type") in FILE_ROW_TYPES}
    absent = [p for p in wanted if p not in by_path]
    if absent:
        res = await session.execute(
            select(Page.target_path, Page.summary).where(
                Page.repository_id == repo_id,
                Page.target_path.in_(absent),
                Page.page_type == "file_page",
                Page.freshness_status != "tombstone",
            )
        )
        for path, summary in res.all():
            hit = {
                "page_id": f"file_page:{path}",
                "target_path": path,
                "title": f"File: {path}",
                "summary": summary or "",
                "snippet": (summary or "")[:200],
                "page_type": "file_page",
                "score": 0.0,
                "_sources": {"call_trace"},
                "_expanded_from": "call_trace",
            }
            hits.append(hit)
            by_path[path] = hit
    for path, score in wanted.items():
        hit = by_path.get(path)
        if hit is not None and hit.get("score", 0.0) < score:
            hit["score"] = score
            hit.setdefault("_sources", set()).add("call_trace")
    hits.sort(key=lambda h: h.get("score", 0.0), reverse=True)
    return hits


# How something gets somewhere: the calls out of the symbol the question names
# answer it. Words of motion along a call chain, not of any one codebase.
_PATH_RE = re.compile(
    r"\b(?:reach(?:es|ed)?|ends? up|gets? (?:to|into|back)|flows? (?:to|into|through)"
    r"|dispatch(?:es|ed)?|propagat\w*|pass(?:es|ed)? (?:to|into|through)|hands? (?:off|over)"
    r"|(?<!stack )trac(?:e|es|ed))\b",
    re.IGNORECASE,
)
# Sized to a reply of about 1-2 KB: three levels of call, the four heaviest
# callees per symbol, the three heaviest of those walked on.
_PATH_DEPTH = 3
_PATH_FANOUT = 4
_PATH_EXPAND = 3
_PATH_MAX_ROWS = 12


def is_call_path_question(question: str) -> bool:
    """True when the question asks how a call travels on, not what one symbol is."""
    if not question or _FAILURE_RE.search(question):
        return False
    return is_sequence_question(question) or bool(_PATH_RE.search(question))


async def _symbol_starts(session: Any, repo_id: str, node_ids: list[str]) -> dict[str, int]:
    """Definition line per indexed symbol; a call into a library has none."""
    if not node_ids:
        return {}
    res = await session.execute(
        select(GraphNode.node_id, GraphNode.start_line).where(
            GraphNode.repository_id == repo_id,
            GraphNode.node_id.in_(node_ids),
            GraphNode.node_type == "symbol",
        )
    )
    return {node_id: start for node_id, start in res.all() if start}


async def symbol_at(session: Any, repo_id: str, path: str, line: int) -> str | None:
    """The callable symbol defined at *path*:*line*, if the graph has one."""
    res = await session.execute(
        select(GraphNode.node_id, GraphNode.kind).where(
            GraphNode.repository_id == repo_id,
            GraphNode.file_path == path,
            GraphNode.start_line == line,
            GraphNode.node_type == "symbol",
        )
    )
    rows = res.all()
    callable_ = [node_id for node_id, kind in rows if kind in _ENTRY_KINDS]
    return (callable_ or [node_id for node_id, _kind in rows] or [None])[0]


def _hop_row(
    caller: str, call_line: int, callee: str, start: int, guessed: set[tuple[str, str]]
) -> str:
    at = f":{call_line}" if call_line < _NO_LINE else ""
    hop = f"{_leaf(caller)} {file_of_symbol(caller)}{at} -> {_leaf(callee)} {file_of_symbol(callee)}:{start}"
    return hop + _guess_note(caller, callee, guessed)


def _mention(question: str, name: str) -> re.Match | None:
    """Where *name*, or its last dotted part, stands in *question* as a whole word."""
    named = None
    for part in dict.fromkeys((name, name.rsplit(".", 1)[-1])):
        named = named or re.search(rf"(?<!\w){re.escape(part)}(?!\w)", question, re.IGNORECASE)
    return named


def names_destination(question: str, name: str) -> bool:
    """True when a motion word comes before *name* and none after: the call ends there.

    "How does a message reach run_job" ends at ``run_job``; "trace how
    handle flows to the store" starts at ``handle``.
    """
    named = _mention(question, name)
    if named is None:
        return False
    motions = [m.start() for m in _PATH_RE.finditer(question)]
    return any(at < named.start() for at in motions) and not any(
        at > named.start() for at in motions
    )


def _picked(
    steps: list[tuple[int, str]], fanout: dict[str, int], words: dict[str, float]
) -> list[str]:
    """The :data:`_PATH_FANOUT` neighbours the question's words name most, then the
    heaviest, returned in call order."""
    def rank(step: tuple[int, str]) -> tuple:
        line, node = step
        return (-_name_score(node.replace("/", " ").replace(".", " "), words), -fanout.get(node, 0), line)

    return [node for _line, node in sorted(sorted(steps, key=rank)[:_PATH_FANOUT])]


def _shipped_steps(
    calls: list[tuple[int, str]],
    starts: dict[str, int],
    seen: set[str],
    exclude_spec: Any,
    flags: FileTestFlags,
) -> list[tuple[int, str]]:
    """The calls into indexed, shipped code (``code_origin``) not yet in the path."""
    from repowise.core.code_origin import path_origin

    def ships(path: str) -> bool:
        return path_origin(path, is_test=flags.get(path)) == "production"

    return [
        (line, t)
        for line, t in calls
        if t in starts and t not in seen
        and ships(file_of_symbol(t))
        and not is_excluded(file_of_symbol(t), exclude_spec)
    ]


async def call_path(
    session: Any, repo_id: str, root: str, exclude_spec: Any = None, *,
    upstream: bool = False, question: str = "",
) -> list[str]:
    """Hops out of *root* (or into it, *upstream*) over walkable call edges, one row each.

    A row reads ``caller file:call line -> callee file:definition line``. Only
    hops through shipped code are kept, so tests, tools and libraries do not
    take the rows a chain needs. Each level keeps the neighbours the
    question's words name, then the heaviest, and walks on from the heaviest.
    """
    if node_is_excluded(root, exclude_spec):
        return []
    flags = await graph_file_tests(session, repo_id)
    words = _question_words(question) if question else {}
    rows: list[str] = []
    seen = {root}
    guessed: set[tuple[str, str]] = set()
    frontier = [root]
    for _depth in range(_PATH_DEPTH):
        calls = await (_callers if upstream else _callees)(
            session, repo_id, frontier, exclude_spec, guessed
        )
        targets = [t for src in frontier for _line, t in calls.get(src, []) if t not in seen]
        starts = await _symbol_starts(session, repo_id, [*targets, *frontier])
        fanout = await _fanout(session, repo_id, list(starts), exclude_spec)
        walked: list[str] = []
        for src in frontier:
            steps = _shipped_steps(calls.get(src, []), starts, seen, exclude_spec, flags)
            line_of = {t: line for line, t in steps}
            for target in _picked(steps, fanout, words):
                seen.add(target)
                walked.append(target)
                ends = (target, src) if upstream else (src, target)
                rows.append(
                    _hop_row(ends[0], line_of[target], ends[1], starts.get(ends[1], 0), guessed)
                )
        if len(rows) >= _PATH_MAX_ROWS:
            return rows[:_PATH_MAX_ROWS]
        frontier = sorted((t for t in walked if fanout.get(t)), key=lambda t: -fanout[t])
        frontier = frontier[:_PATH_EXPAND]
        if not frontier:
            break
    return rows


# "How does X reach Y" names both ends: the route between them answers it, not
# the heaviest calls out of X. Sized like the walk above: six calls deep at
# most, a few hundred symbols visited, three destinations.
# Not "called": "is X called by Y" runs the other way.
_CALL_WORD_RE = re.compile(r"\bcall(?:s|ing)?\b", re.IGNORECASE)
_ROUTE_DEPTH = 6
_ROUTE_MAX_VISITED = 600
_ROUTE_MAX_FOUND = 5000  # symbols one level may add; keeps the IN list under bind-parameter limits
_ROUTE_MAX_ENDS = 3


def _name_spans(question: str, names: set[str]) -> list[tuple[int, int, str]]:
    """``(start, end, name)`` of each name the question mentions on its own.

    ``db`` and ``save`` inside ``db.save`` are parts of that one mention.
    """
    found = [(m.start(), m.end(), name) for name in names if (m := _mention(question, name))]
    return [
        s for s in found
        if not any(o[0] <= s[0] and s[1] <= o[1] and o[1] - o[0] > s[1] - s[0] for o in found)
    ]


def route_ends(question: str, names: set[str]) -> tuple[str, list[str]] | None:
    """``(start, destinations)`` when the question names a symbol, then a motion or
    call word, then the symbols the call should reach; ``None`` otherwise.

    The start is the name closest before the word; the destinations are the
    names after it, in order. A dotted name stands for itself, not for its
    parts. A plain "call" counts ("does X call Y"); a failure question does not.
    """
    if _FAILURE_RE.search(question):
        return None
    spans = _name_spans(question, names)
    for word in [*_PATH_RE.finditer(question), *_CALL_WORD_RE.finditer(question)]:
        before = [s for s in spans if s[1] <= word.start()]
        after = sorted(s for s in spans if s[0] >= word.end())
        if before and after:
            start = max(before, key=lambda s: s[1])[2]
            ends = list(dict.fromkeys(s[2] for s in after if s[2] != start))
            if ends:
                return start, ends[:_ROUTE_MAX_ENDS]
    return None


async def symbols_named(session: Any, repo_id: str, name: str) -> list[str]:
    """Indexed symbols called *name*; ``Owner.leaf`` keeps those under that owner
    when any are, and shipped ones when any are. All of them: the search starts
    from every homonym at once, so it is not told which one the question means."""
    from repowise.core.code_origin import path_origin

    flags = await graph_file_tests(session, repo_id)
    leaf = name.rsplit(".", 1)[-1]
    res = await session.execute(
        select(GraphNode.node_id).where(
            GraphNode.repository_id == repo_id,
            GraphNode.node_type == "symbol",
            GraphNode.name == leaf,
        )
    )
    found = sorted(node_id for (node_id,) in res.all())
    if "." in name:
        owned = [n for n in found if n.endswith("::" + name.replace(".", "::"))]
        found = owned or found
    shipped = [
        n
        for n in found
        if path_origin(path := file_of_symbol(n), is_test=flags.get(path)) == "production"
    ]
    return shipped or found


def _route_rows(
    meet: str, fwd: dict[str, tuple[str, int] | None], bwd: dict[str, tuple[str, int] | None]
) -> list[tuple[str, int, str]]:
    """``(caller, call line, callee)`` hops of the route through *meet*, in call order."""
    head: list[tuple[str, int, str]] = []
    node = meet
    while fwd[node] is not None:
        caller, line = fwd[node]
        head.append((caller, line, node))
        node = caller
    tail: list[tuple[str, int, str]] = []
    node = meet
    while bwd[node] is not None:
        callee, line = bwd[node]
        tail.append((node, line, callee))
        node = callee
    return [*reversed(head), *tail]


async def _route_level(
    session: Any, repo_id: str, front: list[str], mine: dict, other: dict, upstream: bool,
    exclude_spec: Any, guessed: set[tuple[str, str]],
) -> dict[str, None] | None:
    """Reach one level out of *front*, recording each new symbol's parent hop in *mine*.

    Returns the symbols reached (between the ends, only indexed shipped code),
    or ``None`` when the level is too wide to query.
    """
    calls = await _calls(
        session, repo_id, front, upstream=upstream, exclude_spec=exclude_spec, guessed=guessed
    )
    found = {t: None for src in front for _line, t in calls.get(src, []) if t not in mine}
    if len(found) > _ROUTE_MAX_FOUND:
        return None
    defined = await _symbol_starts(session, repo_id, list(found))
    seen = set(mine)
    flags = await graph_file_tests(session, repo_id)
    walkable = {
        t
        for src in front
        for _line, t in _shipped_steps(calls.get(src, []), defined, seen, exclude_spec, flags)
    }
    new: dict[str, None] = {}
    steps = [(src, line, t) for src in sorted(front) for line, t in calls.get(src, [])]
    for src, line, t in steps:
        if t not in other and t not in walkable:
            continue
        if t not in mine:
            new[t] = None
            mine[t] = (src, line)
        elif t in new and mine[t][1] >= _NO_LINE > line:
            # Reached at this level without a call line: one with it wins.
            mine[t] = (src, line)
    return new


async def _best_route(
    session: Any, repo_id: str, meets: list[str], fwd: dict, bwd: dict, guessed: set[tuple[str, str]]
) -> list[str]:
    """Rows of the shortest route through one of *meets*, fewest hops without a call line first."""
    routes = [_route_rows(t, fwd, bwd) for t in meets]
    best = min(routes, key=lambda r: (len(r), sum(1 for hop in r if hop[1] >= _NO_LINE)))
    defined = await _symbol_starts(session, repo_id, [hop[2] for hop in best])
    return [
        _hop_row(caller, line, callee, defined.get(callee, 0), guessed)
        for caller, line, callee in best
    ]


async def call_route(
    session: Any, repo_id: str, starts: list[str], ends: list[str], exclude_spec: Any = None
) -> list[str]:
    """The shortest call route from any of *starts* to any of *ends*, one row per hop.

    Searched from both ends at once, a level at a time from the smaller side,
    so a start with many calls does not spend the budget before the route is
    found. Hops between the ends stay in indexed, shipped code. Among routes of
    one length, the one with the most call lines wins. Empty when none is found
    within :data:`_ROUTE_DEPTH` calls.
    """
    # An excluded end never seeds a frontier, so no route starts or stops in one.
    fwd: dict[str, tuple[str, int] | None] = dict.fromkeys(
        s for s in starts if not node_is_excluded(s, exclude_spec)
    )
    bwd: dict[str, tuple[str, int] | None] = dict.fromkeys(
        e for e in ends if not node_is_excluded(e, exclude_spec)
    )
    if set(fwd) & set(bwd):
        return []
    fwd_front, bwd_front = list(fwd), list(bwd)
    guessed: set[tuple[str, str]] = set()
    for _level in range(_ROUTE_DEPTH):
        if not fwd_front or not bwd_front or len(fwd) + len(bwd) > _ROUTE_MAX_VISITED:
            break
        upstream = len(bwd_front) < len(fwd_front)
        front, mine, other = (bwd_front, bwd, fwd) if upstream else (fwd_front, fwd, bwd)
        new = await _route_level(session, repo_id, front, mine, other, upstream, exclude_spec, guessed)
        if new is None:
            break
        meets = [t for t in new if t in other]
        if meets:
            return await _best_route(session, repo_id, meets, fwd, bwd, guessed)
        if upstream:
            bwd_front = list(new)
        else:
            fwd_front = list(new)
    return []
