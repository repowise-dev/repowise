"""Call-graph callers as evidence for "who calls / triggers X" questions.

Retrieval answers from pages, which describe what a file does rather than who
reaches it. When the question asks for callers and names a symbol (or
retrieval's top file has a symbol matching the question), the graph's callers
of that symbol are served as ``graph_callers``, production first. Every other
question is untouched.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.diff_risk.markers import HASH_COMMENT_LANGUAGES
from repowise.core.analysis.security.masking import mask_comments_and_strings, mask_dialect
from repowise.core.evidence.ingest import load_origins
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.models import TRIGGER_EDGE_TYPES
from repowise.core.ingestion.resolution_basis import GUESS_PHRASE, is_guess
from repowise.core.ingestion.symbol_identity import constructs_label, file_of_symbol
from repowise.core.persistence.crud import construction_edges, get_graph_nodes_by_ids
from repowise.core.persistence.models import GraphEdge, GraphNode
from repowise.server._test_flags import FileTestFlags
from repowise.server.mcp_server._budget import cap_collection
from repowise.server.mcp_server._edit_sites import (
    CALL_LINE_FIELDS,
    attach_call_text,
    call_line_fields,
    drop_call_line,
)
from repowise.server.mcp_server._graph_files import graph_file_tests
from repowise.server.mcp_server._helpers import (
    fetch_allowed_edges,
    filter_dicts_by_key,
    is_excluded,
    node_is_excluded,
    read_repo_file_text,
)
from repowise.server.mcp_server._line_hits import _files_holding
from repowise.server.mcp_server._query_shape import _has_code_extension, _unmistakably_code
from repowise.server.mcp_server._wrapper_callers import (
    MIN_CALL_CONFIDENCE,
    files_importing,
    forwarding_wrapper_callers,
)
from repowise.server.mcp_server.tool_answer.config import _RELEVANCE_NAME_WEIGHT
from repowise.server.mcp_server.tool_answer.hydration import _text_stems

_log = logging.getLogger("repowise.mcp.answer")

_SUBJECT = (
    r"\b(?:who|which|what)(?:\s+(?:non-test|production|source|other|file|files|function|"
    r"functions|method|methods|code|module|modules|class|classes|component|components|"
    r"service|services|package|packages|handler|handlers|caller|callers|part|parts|place|"
    r"places|script|scripts))*\s+(?:would\s+|will\s+|can\s+|could\s+|might\s+)?"
)
#: Asks who reaches a symbol. Strong enough to resolve the symbol from retrieval
#: when the question does not name one.
_CALLER_QUESTION = re.compile(
    _SUBJECT + r"(?:calls?|invokes?|triggers?)\b"
    r"|\bwhere\s+(?:is|are|was|were)\s+[^?]{1,80}?\s+(?:called|invoked|triggered)\b"
    r"|\bcallers?\s+of\b|\bwhat\s+(?:would\s+|will\s+)?breaks?\b",
    re.IGNORECASE,
)
#: Caller verbs that also describe ordinary "where is X done" questions, so they
#: count only when the question names the symbol itself.
_NAMED_CALLER_QUESTION = re.compile(
    _SUBJECT + r"(?:uses?|registers?|references?|imports?|depends?\s+on)\b"
    r"|\bwhere\s+(?:is|are|was|were)\s+[^?]{1,80}?\s+(?:used|registered|referenced|imported)\b"
    r"|\bdepend(?:s|ing)?\s+on\b|\bused\s+by\b",
    re.IGNORECASE,
)
#: Asks who queues a job. These words describe much else, so they count only when the
#: question names the symbol and the graph holds a start of it.
_START_QUESTION = re.compile(
    _SUBJECT + r"(?:starts?|queues?|enqueues?)\b"
    r"|\bwhere\s+(?:is|are|was|were)\s+[^?]{1,80}?\s+(?:started|queued|enqueued)\b",
    re.IGNORECASE,
)

#: Asks which file or function wires something up, or what must change, without
#: necessarily naming a symbol: "which non-test file dynamically loads it".
_IMPACT_SUBJECT = (
    r"\b(?:which|what)(?:\s+[\w-]+){0,3}?\s+(?:files?|modules?|functions?|methods?|"
    r"class(?:es)?|components?|services?|packages?|handlers?|callers?|scripts?|code)"
    r"\s+(?:\w+ly\s+)?"
)
_IMPACT_QUESTION = re.compile(
    _IMPACT_SUBJECT + r"(?:calls?|invokes?|triggers?|imports?|re-?exports?|"
    r"registers?|references?|depends?\s+on|dispatch(?:es)?|wires?|fires?|"
    r"subscribes?|persists?)\b"
    r"|\bmust\s+change\b|\bwould\s+need\s+(?:updating|to\s+change)\b",
    re.IGNORECASE,
)
#: "uses" and "loads" also describe style or speed ("which file uses tabs"), so
#: they count only with a code name or a pronoun object.
_WEAK_IMPACT_QUESTION = re.compile(
    _IMPACT_SUBJECT + r"(?:uses?|loads?)\b(?P<pronoun>\s+(?:it|this|that|them)\b)?",
    re.IGNORECASE,
)

_TARGET_KINDS = ("function", "method", "class")
#: A name with more definitions than this is too generic to answer for.
_MAX_DEFS_PER_NAME = 4
_MAX_TARGETS = 4
#: Two of the question's terms in the symbol's own name.
_MIN_RETRIEVED_RELEVANCE = 2 * _RELEVANCE_NAME_WEIGHT
_MAX_RETRIEVED_TARGETS = 2
#: Callers fetched per target; the served block is cut to _MAX_ROWS after the
#: production-first sort.
_MAX_DIRECT = 50
_MAX_IMPORTER_ROWS = 3
_MAX_ROWS = 8
#: Test rows kept beside production ones when the reply also names unresolved calls.
_MAX_TEST_ROWS_BESIDE = 2
#: A name written in more files than this is too common for a count to say anything.
_MAX_UNRESOLVED_READ = 200


class CallerEvidence(NamedTuple):
    """Rows for what calls or starts a target, production first; whether the question named it."""

    rows: list[dict]
    named: bool = False
    #: ``(name, files)``: production files with a member call of the target's name and no edge for it.
    unresolved: tuple[str, int] = ("", 0)

    @property
    def graph_answered(self) -> bool:
        """A named target production code calls or starts directly: enough to grade on.

        Hop and importer rows are leads, and a target resolved from retrieval
        may be the wrong symbol, so neither lifts a grade.
        """
        return self.named and any(
            r["edge_type"] in TRIGGER_EDGE_TYPES and "via_wrapper" not in r and not r.get("test")
            for r in self.rows
        )


NO_EVIDENCE = CallerEvidence([])


def is_caller_question(question: str, question_ids: set[str]) -> bool:
    """Whether the question asks who calls, triggers or depends on something."""
    if _CALLER_QUESTION.search(question):
        return True
    return bool(_named_ids(question_ids, question)) and bool(_NAMED_CALLER_QUESTION.search(question))


def may_ask_for_callers(question: str, question_ids: set[str]) -> bool:
    """A caller question, or one asking who starts a named symbol as a job."""
    return is_caller_question(question, question_ids) or (
        bool(_named_ids(question_ids, question)) and bool(_START_QUESTION.search(question))
    )


def is_impact_question(question: str, question_ids: set[str]) -> bool:
    """A caller question, or one asking which code wires, loads or must change for something."""
    if is_caller_question(question, question_ids) or _IMPACT_QUESTION.search(question):
        return True
    weak = _WEAK_IMPACT_QUESTION.search(question)
    return bool(weak) and bool(weak.group("pronoun") or _named_ids(question_ids, question))


#: A name as a question writes it: ``run``, ``Foo.run``, ``Foo::run``, ``src/a.rs::Foo::run``.
#: Never tried from inside a run of punctuation, or a long one takes quadratic time.
_WRITTEN_NAME = re.compile(r"(?<![./\\-])[\w./\\-]*\w(?:::[A-Za-z_]\w*)*")
_SIGNATURE = re.compile(r"\([^()]*\)")
#: Scopes that name no type or module of their own.
_RELATIVE_SCOPES = frozenset({"crate", "self", "super", "Self", "static", "parent"})


def _named_ids(question_ids: set[str], question: str) -> list[str]:
    """Code-shaped identifiers the question asks about, ``A::b`` as ``A.b``.

    A bare leaf yields to the qualified form naming it. So do its qualifier and the types
    in its signature, unless the question also names them apart: "who calls Foo.run" does
    not ask who calls ``Foo``.
    """
    ids = {q for q in question_ids if _unmistakably_code(q)}
    qualified: set[str] = set()
    apart: set[str] = set()
    pos = 0
    while match := _WRITTEN_NAME.search(question, pos):
        pos = match.end()
        name = _scoped_name(match[0])
        if "." in name and ("::" in match[0] or name in ids):
            qualified.add(name)
            if signature := _SIGNATURE.match(question, pos):
                pos = signature.end()
        else:
            apart.update(re.findall(r"\w+", name))
    if qualified:
        ids = (ids & apart) | qualified
    leaves = {q.rsplit(".", 1)[-1] for q in ids if "." in q}
    return sorted(q for q in ids if "." in q or q not in leaves)


def _scoped_name(written: str) -> str:
    """``A::b`` as ``A.b``: a file in front as its module, a PHP namespace or relative scope dropped."""
    head, *names = written.split("::")
    if not names:
        return written
    if _has_code_extension(head):
        module = head.rpartition(".")[0].replace("\\", "/").removeprefix("./").strip("/")
        return ".".join([*module.split("/"), *names])
    names.insert(0, re.split(r"[\\/]", head)[-1])
    while len(names) > 1 and names[0] in _RELATIVE_SCOPES:
        del names[0]
    return ".".join(names)


def _scope(node: GraphNode) -> str:
    """Everything the node's name stands in, folders first: ``src.daemon.Daemon``."""
    path, _, local = node.node_id.partition("::")
    module = path.rpartition(".")[0] or path
    return ".".join([module.replace("/", "."), *local.replace("::", ".").split(".")[:-1]]).lower()


def _in_scope(defs: list[GraphNode], qualifier: str) -> list[GraphNode]:
    """The *defs* that *qualifier* (``Foo`` in ``Foo.run``) names the parent or module of.

    Those whose scope ends in all of a longer one (``billing.Client``), where there are any.
    """
    defs = [n for n in defs if _qualifier_matches(n, qualifier)]
    whole = f".{qualifier.lower()}"
    return [n for n in defs if f".{_scope(n)}".endswith(whole)] or defs


def _qualifier_matches(node: GraphNode, qualifier: str) -> bool:
    """Whether ``qualifier`` (``Foo`` in ``Foo.run``) names the node's parent or module."""
    want = qualifier.rsplit(".", 1)[-1].lower()
    local = node.node_id.split("::", 1)[-1].replace("::", ".")
    parents = {
        *(part.lower() for part in (node.qualified_name or "").split(".")[:-1]),
        *(part.lower() for part in local.split(".")[:-1]),
    }
    return want in parents or PurePosixPath(node.file_path or "").stem.lower() == want


async def _named_targets(
    session: AsyncSession,
    repo_id: str,
    names: list[str],
    question: str = "",
    exclude_spec: Any = None,
    flags: FileTestFlags | None = None,
) -> list[GraphNode]:
    if flags is None:
        flags = await graph_file_tests(session, repo_id)
    res = await session.execute(
        select(GraphNode).where(
            GraphNode.repository_id == repo_id,
            GraphNode.node_type == "symbol",
            GraphNode.name.in_({n.rsplit(".", 1)[-1] for n in names}),
            GraphNode.kind.in_(_TARGET_KINDS),
        )
    )
    by_leaf: dict[str, list[GraphNode]] = {}
    for node in res.scalars().all():
        if (
            node.file_path
            and not flags.is_test(node.file_path, node.language)
            and not is_excluded(node.file_path, exclude_spec)
        ):
            by_leaf.setdefault(node.name, []).append(node)
    modules = await _modules_meant(session, repo_id, names, question, flags)
    out: list[GraphNode] = []
    for name in names:
        qualifier, _, leaf = name.rpartition(".")
        defs = by_leaf.get(leaf, [])
        if leaf in modules:
            paths, rest = modules[leaf]
            # A same-named def elsewhere stays only when its own location is on topic.
            defs = [n for n in defs if n.file_path in paths or rest & _owner_words(n)]
        # A qualifier that matches no definition drops the name rather than
        # widening it to every same-named symbol.
        if qualifier:
            defs = _in_scope(defs, qualifier)
        if 0 < len(defs) <= _MAX_DEFS_PER_NAME:
            out.extend(n for n in sorted(defs, key=lambda n: n.node_id) if n not in out)
    return out[:_MAX_TARGETS]


async def _modules_meant(
    session: AsyncSession, repo_id: str, names: list[str], question: str, flags: FileTestFlags
) -> dict[str, tuple[set[str], set[str]]]:
    """Bare names the question uses for a module of that file stem.

    ``symbol_identity`` can be a module and a function in another file. The
    question means the module when the rest of its words name the module's own
    definitions ("how does symbol_identity assign discriminators" names
    ``symbol_discriminator``). Maps each name to the module's files and those
    other words. Lowercase names only: a capitalised one names a type, whose
    file is often named after it.
    """
    files = _module_files(flags, {n for n in names if "." not in n and n[:1].islower()})
    if not files:
        return {}
    res = await session.execute(
        select(GraphNode.file_path, GraphNode.name).where(
            GraphNode.repository_id == repo_id,
            GraphNode.node_type == "symbol",
            GraphNode.file_path.in_(set().union(*files.values())),
        )
    )
    defined: dict[str, set[str]] = {}
    for path, name in res.all():
        defined.setdefault(path, set()).update(_text_stems(name or ""))
    # The caller phrase ("where is it called") says nothing about the topic.
    topic = _NAMED_CALLER_QUESTION.sub(" ", _CALLER_QUESTION.sub(" ", question))
    out: dict[str, tuple[set[str], set[str]]] = {}
    for name, paths in files.items():
        rest = _text_stems(topic) - _text_stems(name)
        if rest & set().union(*(defined.get(p, set()) for p in paths)):
            out[name] = (paths, rest)
    return out


def _module_files(flags: FileTestFlags, names: set[str]) -> dict[str, set[str]]:
    """The production files each of *names* is the file stem of."""
    files: dict[str, set[str]] = {}
    if not names:
        return files
    for path in flags:
        stem = PurePosixPath(path).stem
        if stem in names and not flags.is_test(path):
            files.setdefault(stem, set()).add(path)
    return files


def _owner_words(node: GraphNode) -> set[str]:
    """The words of a def's file name and its own scoped name."""
    local = node.node_id.split("::", 1)[-1]
    return _text_stems(f"{PurePosixPath(node.file_path or '').stem} {local}")


async def _retrieved_targets(
    session: AsyncSession, repo_id: str, hits: list[dict], flags: FileTestFlags
) -> list[GraphNode]:
    """The top hit's symbols whose names carry the question's terms."""
    top = hits[0] if hits else {}
    path = top.get("target_path")
    if not path or flags.is_test(path):
        return []
    picked = sorted(
        (
            s
            for s in top.get("symbols") or []
            if s.get("kind") in _TARGET_KINDS
            and (s.get("_relevance") or 0) >= _MIN_RETRIEVED_RELEVANCE
        ),
        key=lambda s: (-(s.get("_relevance") or 0), s.get("start_line") or 0),
    )[:_MAX_RETRIEVED_TARGETS]
    if not picked:
        return []
    res = await session.execute(
        select(GraphNode).where(
            GraphNode.repository_id == repo_id,
            GraphNode.node_type == "symbol",
            GraphNode.file_path == path,
            GraphNode.name.in_([s["name"] for s in picked]),
        )
    )
    order = {s["name"]: i for i, s in enumerate(picked)}
    return sorted(res.scalars().all(), key=lambda n: (order.get(n.name, 99), n.node_id))


def caller_row(
    caller: str,
    file: str,
    line: int | None,
    target: str,
    edge_type: str,
    called_at: dict[str, int] | None = None,
    *,
    guess: bool = False,
) -> dict:
    row: dict[str, Any] = {"caller": caller, "file": file}
    # A module-level caller sits at line 0, which names no line to open.
    if line:
        row["line"] = line
    row |= called_at or {}
    row["target"] = target
    row["edge_type"] = edge_type
    if guess:
        row["guess"] = True
    return row


def guess_note(row: dict) -> str:
    """The end of a sentence stating *row*: empty unless its link is a guess."""
    return f" ({GUESS_PHRASE})" if row.get("guess") else ""


async def _direct_edges(
    session: AsyncSession,
    repo_id: str,
    target: GraphNode,
    *,
    cross_file: bool,
    exclude_spec: Any = None,
) -> list[GraphEdge]:
    """One target's inbound calls and job starts, capped on their own so a hub cannot
    starve the rest.

    Callers in excluded files are dropped before the cap, so they never take an
    allowed caller's place.
    """
    stmt = (
        select(GraphEdge)
        .where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.target_node_id == target.node_id,
            GraphEdge.edge_type.in_(TRIGGER_EDGE_TYPES),
            GraphEdge.confidence >= MIN_CALL_CONFIDENCE,
        )
        # Calls first, so job starts never push one past the cap.
        .order_by(
            GraphEdge.edge_type,
            GraphEdge.confidence.desc(),
            GraphEdge.source_node_id,
            GraphEdge.id,
        )
    )
    found = await fetch_allowed_edges(
        session,
        stmt,
        exclude_spec,
        limit=_MAX_DIRECT,
        endpoints=lambda row: (row[0].source_node_id,),
    )
    return [
        e
        for (e,) in found
        if e.source_node_id != target.node_id
        and not (cross_file and file_of_symbol(e.source_node_id) == target.file_path)
    ]


async def _construction_edges(
    session: AsyncSession,
    repo_id: str,
    targets: list[GraphNode],
    *,
    cross_file: bool,
    exclude_spec: Any = None,
) -> dict[str, list[GraphEdge]]:
    """Per Python ``__init__`` target, the calls constructing its class, as its direct rows are read.

    The same floor, cap and exclusions; a retrieved target keeps only callers
    in other files.
    """
    found = await construction_edges(session, repo_id, [t.node_id for t in targets])
    files = {t.node_id: t.file_path for t in targets}
    return {
        init: [
            e
            for e in edges
            if (e.confidence or 0) >= MIN_CALL_CONFIDENCE
            and not node_is_excluded(e.source_node_id, exclude_spec)
            and not (cross_file and file_of_symbol(e.source_node_id) == files[init])
        ][:_MAX_DIRECT]
        for init, edges in found.items()
    }


def _construction_rows(
    edges: list[GraphEdge], nodes: dict[str, GraphNode], seen: set[str]
) -> list[dict]:
    """Caller rows for calls constructing a target's class, ``via: constructs Foo``; *seen* grows."""
    rows = []
    for e in edges:
        if e.source_node_id in seen:
            continue
        seen.add(e.source_node_id)
        src = nodes.get(e.source_node_id)
        row = caller_row(
            e.source_node_id,
            src.file_path if src else file_of_symbol(e.source_node_id),
            src.start_line if src else None,
            e.target_node_id,
            "calls",
            call_line_fields(e.call_lines_json),
            guess=is_guess(e.resolution_origin, e.source_node_id),
        )
        row["via"] = constructs_label(e.target_node_id)
        rows.append(row)
    return rows


def _log_search_error(search: asyncio.Task) -> None:
    """Read the error of a file search that a failed graph query leaves unawaited."""
    if not search.cancelled() and (error := search.exception()):
        _log.debug(
            "get_answer: file search beside the graph lookup failed; "
            "a lookup error logged before this one has another cause",
            exc_info=error,
        )


async def caller_evidence(
    session: AsyncSession,
    repo_id: str,
    question: str,
    question_ids: set[str],
    hits: list[dict],
    exclude_spec: Any = None,
    repo_root: str | Path | None = None,
) -> CallerEvidence:
    """Graph callers of the symbol a caller question asks about, production first.

    Named targets list every caller; a target resolved from retrieval lists only
    callers in other files, since its own file's plumbing is not what triggers
    it. A forwarding wrapper's callers come one hop further (``via_wrapper``),
    and a production caller nothing in production calls is followed to the
    files importing it by name, which is how a handler or extension gets
    registered. Served call rows carry ``call_line`` and its live ``text``.
    """
    if not may_ask_for_callers(question, question_ids):
        return NO_EVIDENCE
    named = _named_ids(question_ids, question)
    flags = await graph_file_tests(session, repo_id)
    targets = (
        await _named_targets(session, repo_id, named, question, exclude_spec, flags)
        if named
        else []
    )
    cross_file = not targets
    if cross_file:
        if not _CALLER_QUESTION.search(question):
            return NO_EVIDENCE
        targets = await _retrieved_targets(session, repo_id, hits, flags)
    if not targets:
        return NO_EVIDENCE

    # Started here, so git reads the files while the graph is queried.
    written_in = None
    if (
        repo_root is not None
        and not cross_file
        and len(targets) == 1
        and _CALLER_QUESTION.search(question)
    ):
        written_in = asyncio.create_task(
            asyncio.to_thread(_files_holding, Path(repo_root), targets[0].name, word=True)
        )
        written_in.add_done_callback(_log_search_error)

    edges = {
        t.node_id: await _direct_edges(
            session, repo_id, t, cross_file=cross_file, exclude_spec=exclude_spec
        )
        for t in targets
    }
    built = await _construction_edges(
        session, repo_id, targets, cross_file=cross_file, exclude_spec=exclude_spec
    )
    nodes = await get_graph_nodes_by_ids(
        session,
        repo_id,
        list({e.source_node_id for es in (*edges.values(), *built.values()) for e in es}),
    )

    rows: list[dict] = []
    seen: set[str] = set()
    for target in targets:
        mine = edges[target.node_id]
        for e in mine:
            # A function may call one target and queue another: a start is a row of its own.
            if e.edge_type == "calls":
                if e.source_node_id in seen:
                    continue
                seen.add(e.source_node_id)
            src = nodes.get(e.source_node_id)
            rows.append(
                caller_row(
                    e.source_node_id,
                    src.file_path if src else file_of_symbol(e.source_node_id),
                    src.start_line if src else None,
                    target.node_id,
                    e.edge_type,
                    call_line_fields(e.call_lines_json),
                    guess=is_guess(e.resolution_origin, e.source_node_id),
                )
            )
        hop = await forwarding_wrapper_callers(
            session,
            repo_id,
            target,
            [e.source_node_id for e in mine],
            known_nodes=nodes,
            exclude_spec=exclude_spec,
        )
        for h in hop:
            caller = h.get("symbol_id") or h["file"]
            if caller in seen or (cross_file and h["file"] == target.file_path):
                continue
            seen.add(caller)
            row = caller_row(
                caller,
                h["file"],
                h.get("line"),
                target.node_id,
                h.get("edge_type") or "imports",
                {key: h[key] for key in CALL_LINE_FIELDS if key in h},
                guess=bool(h.get("guess")),
            )
            if h.get("wholesale"):
                row["wholesale"] = True
            row["via_wrapper"] = h["via_wrapper"]
            rows.append(row)
    # After every target's own rows, so a constructing caller never takes the
    # place of a direct row another target has.
    rows.extend(
        _construction_rows([e for t in targets for e in built.get(t.node_id, ())], nodes, seen)
    )

    rows.extend(await _registering_files(session, repo_id, rows, nodes, exclude_spec, flags))
    for row in rows:
        if flags.is_test(row["file"]):
            row["test"] = True
    rows = filter_dicts_by_key(rows, "file", exclude_spec)
    starts = any(r["edge_type"] == "starts_job" for r in rows)
    asks_callers = is_caller_question(question, question_ids)
    if not starts and not asks_callers:
        return NO_EVIDENCE
    # The kind asked about first, so another target's rows never push it past the row limit.
    rank = {"calls": 0, "starts_job": 1 if asks_callers else -1} if starts else {}
    rows.sort(key=lambda r: (bool(r.get("test")), rank.get(r["edge_type"], 2)))
    await attach_call_text(repo_root, rows[:_MAX_ROWS])
    # Unserved rows are never checked against the live file.
    for row in rows[_MAX_ROWS:]:
        drop_call_line(row)
    unresolved = ("", 0)
    if written_in is not None:
        name = targets[0].name
        count = await _unresolved_files(
            session, repo_id, Path(repo_root), name, await written_in, exclude_spec, flags
        )
        unresolved = (name, count)
    return CallerEvidence(rows, named=not cross_file, unresolved=unresolved)


async def _unresolved_files(
    session: AsyncSession,
    repo_id: str,
    root: Path,
    name: str,
    written_in: list[str] | None,
    exclude_spec: Any,
    flags: FileTestFlags,
) -> int:
    """How many production files call a member named *name* with no edge for any such call.

    A call through a receiver whose type the resolver cannot tell has no edge,
    so the graph's callers alone read as if these files did not exist.
    *written_in* is the files holding the name, ``None`` when git cannot say.
    """
    code = REGISTRY.all_code_extensions()
    paths = {
        p
        for p in written_in or ()
        if PurePosixPath(p).suffix.lower() in code and not is_excluded(p, exclude_spec)
    }
    if not paths:
        return 0
    nodes = (
        await session.execute(
            select(GraphNode.node_id, GraphNode.file_path).where(
                GraphNode.repository_id == repo_id,
                GraphNode.node_type == "symbol",
                GraphNode.name == name,
            )
        )
    ).all()
    # A file defining the name most likely calls its own.
    paths -= {path for _id, path in nodes}
    resolved = await session.scalars(
        select(GraphEdge.source_node_id).where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.target_node_id.in_([node_id for node_id, _path in nodes]),
            GraphEdge.edge_type.in_(TRIGGER_EDGE_TYPES),
            GraphEdge.confidence >= MIN_CALL_CONFIDENCE,
        )
    )
    paths -= {file_of_symbol(source) for source in resolved}
    origins = await load_origins(session, repo_id, paths, test_flags=flags)
    paths = {p for p in paths if origins.get(p) == "production"}
    if len(paths) > _MAX_UNRESOLVED_READ:
        return 0
    return await asyncio.to_thread(_count_member_callers, root, paths, name)


def _count_member_callers(root: Path, paths: set[str], name: str) -> int:
    """How many of *paths* call *name* on something, outside comments and strings.

    Only member calls: a bare ``name(`` is also how C declares a function and
    how Go lists an interface's method, and ``Type::name(`` how C++ defines one.
    ``...name(`` spreads a bare call.
    Ceiling: a comment style the masker does not know (Lua's ``--``) counts.
    """
    call = re.compile(rf"(?:(?<!\.)\.|->)\s*{re.escape(name)}\s*\(")
    count = 0
    for path in paths:
        text = read_repo_file_text(root, path)
        if not text or not call.search(text):
            continue
        language = REGISTRY.from_extension(PurePosixPath(path).suffix.lower())
        code = mask_comments_and_strings(
            text, hash_comments=language in HASH_COMMENT_LANGUAGES, **mask_dialect(path)
        )
        count += bool(call.search(code))
    return count


async def _registering_files(
    session: AsyncSession,
    repo_id: str,
    rows: list[dict],
    nodes: dict[str, GraphNode],
    exclude_spec: Any = None,
    flags: FileTestFlags | None = None,
) -> list[dict]:
    """Files importing, by name, a production caller that no production code calls.

    A caller in an excluded file does not count as production code calling it,
    so it cannot suppress an allowed importer.
    """
    if flags is None:
        flags = await graph_file_tests(session, repo_id)
    callers = [
        nodes[r["caller"]]
        for r in rows
        if r["edge_type"] in TRIGGER_EDGE_TYPES
        and "via_wrapper" not in r
        and r["caller"] in nodes
        and nodes[r["caller"]].kind in ("function", "method", "class")
        and not flags.is_test(r["file"])
    ]
    if not callers:
        return []
    res = await session.execute(
        select(GraphEdge.source_node_id, GraphEdge.target_node_id).where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.target_node_id.in_([c.node_id for c in callers]),
            GraphEdge.edge_type == "calls",
            GraphEdge.confidence >= MIN_CALL_CONFIDENCE,
        )
    )
    called = {
        dst
        for src, dst in res.all()
        if not flags.is_test(file_of_symbol(src)) and not node_is_excluded(src, exclude_spec)
    }
    unreached = [c for c in callers if c.node_id not in called]
    if not unreached:
        return []
    listed = {r["file"] for r in rows} | {c.file_path for c in unreached}
    # A wholesale import (a barrel, ``import *``) does not say this symbol is used.
    imported = [
        t for t in await files_importing(session, repo_id, unreached, listed, exclude_spec) if t[3]
    ]
    # Production importers first, so a test importing the same symbol cannot
    # take the only slots.
    imported.sort(key=lambda t: flags.is_test(t[0]))
    return [
        caller_row(importer, importer, None, symbol_id, "imports")
        for importer, _conf, symbol_id, _named in imported[:_MAX_IMPORTER_ROWS]
    ]


def attach_graph_callers(payload: dict, evidence: CallerEvidence) -> dict:
    """Add ``graph_callers`` (shared count fields when cut) and the keyless answer lead.

    The lead is written from every row, not the served cut, so its counts are
    true; the projection states it only where no model wrote the answer.
    """
    said = [caller_sentence(evidence.rows), unresolved_sentence(evidence)]
    if evidence.rows:
        emitted = _rows_beside_unresolved(evidence.rows) if said[1] else None
        cap_collection(payload, "graph_callers", evidence.rows, _MAX_ROWS, emitted=emitted)
    if any(said):
        payload["_graph_callers_answer"] = " ".join(filter(None, said))
    return payload


def _rows_beside_unresolved(rows: list[dict]) -> list[dict]:
    """The served rows with fewer tests, where production callers already answer.

    The unresolved calls are what the reader needs next; the lead still counts
    every test caller.
    """
    served = rows[:_MAX_ROWS]
    production = [r for r in served if not r.get("test")]
    tests = [r for r in served if r.get("test")]
    return production + tests[:_MAX_TEST_ROWS_BESIDE] if production else served


def unresolved_sentence(evidence: CallerEvidence) -> str | None:
    """That files call the target's name without an edge; never that they call the target."""
    name, files = evidence.unresolved
    if not files:
        return None
    called = any(not r.get("test") and r["edge_type"] == "calls" for r in evidence.rows)
    more = "more " if called else ""
    who = f"{files} {more}production " + ("file calls" if files == 1 else "files call")
    return f'{who} this name, unresolved by the graph: search_codebase("{name}").'


def short_id(symbol_id: str) -> str:
    return symbol_id.split("::")[-1] if "::" in symbol_id else symbol_id


def _target_names(rows: list[dict]) -> dict[str, str]:
    """What to call each target the rows hold beside another of its name.

    Its class and name where that tells it apart (``Client.send``), else its name and file.
    """
    named: dict[str, set[str]] = {}
    for row in rows:
        named.setdefault(short_id(row["target"]), set()).add(row["target"])
    out: dict[str, str] = {}
    for name, targets in named.items():
        if len(targets) < 2:
            continue
        owned = {t: ".".join(t.split("::")[1:]) for t in targets}
        files = {t: t.split("::")[0] for t in targets}
        stems = Counter(PurePosixPath(f).name for f in files.values())
        for t in targets:
            base = PurePosixPath(files[t]).name
            alone = "." in owned[t] and list(owned.values()).count(owned[t]) == 1
            out[t] = owned[t] if alone else f"{name} in {base if stems[base] == 1 else files[t]}"
    return out


def _phrase(row: dict, names: dict[str, str]) -> str:
    return _statement(row, names) + guess_note(row)


def _statement(row: dict, names: dict[str, str]) -> str:
    line = row.get("call_line") or row.get("line")
    where = f"{row['file']}:{line}" if line is not None else row["file"]
    if more := row.get("call_lines_total", 1) - 1:
        where += f" and {more} more line{'s' if more > 1 else ''}"
    target = names.get(row["target"]) or short_id(row["target"])
    wrapper = row.get("via_wrapper")
    # A same-named caller or wrapper would read "X calls X"; the file tells them apart.
    if target in (short_id(row["caller"]), short_id(wrapper or "")):
        target = f"{target} in {row['target'].split('::')[0]}"
    if row["edge_type"] == "imports":
        if wrapper and row.get("wholesale"):
            return (
                f"{row['file']} loads {wrapper.split('::')[0]} wholesale, whose "
                f"{short_id(wrapper)} wraps {target}"
            )
        if wrapper:
            return (
                f"{row['file']} imports wrapper {short_id(wrapper)} "
                f"({wrapper.split('::')[0]}), which calls {target}"
            )
        return f"{row['file']} imports {target}"
    if wrapper:
        return f"{short_id(row['caller'])} ({where}) calls {target} via wrapper {short_id(wrapper)}"
    if row["edge_type"] == "starts_job":
        return (
            f"{short_id(row['caller'])} ({where}) starts {target} as a job, which runs separately"
        )
    if row.get("via"):
        # A construction row: ``constructs Foo``.
        built = f"constructs {names[row['target']]}" if row["target"] in names else row["via"]
        return f"{short_id(row['caller'])} ({where}) {built}"
    return f"{short_id(row['caller'])} ({where}) calls {target}"


def caller_lines(rows: list[dict]) -> list[str]:
    """One plain sentence per caller row, production rows first as served."""
    names = _target_names(rows)
    return [_phrase(r, names) + (" [test]" if r.get("test") else "") for r in rows[:_MAX_ROWS]]


def caller_sentence(rows: list[dict]) -> str | None:
    """The keyless ``answer`` lead: production rows, then the counts of the rest and of test rows."""
    production = [r for r in rows if not r.get("test")]
    names = _target_names(rows)
    tests = Counter(
        (kind, name)
        for _, kind, name in {
            (r["caller"], r["edge_type"], names.get(r["target"], "")) for r in rows if r.get("test")
        }
    )
    parts = [_phrase(r, names) for r in production[:_MAX_ROWS]]
    if (more := len(production) - _MAX_ROWS) > 0:
        # Each target's callers are read up to a cap.
        floor = "at least " if len(rows) >= _MAX_DIRECT else ""
        parts.append(f"{floor}{more} more not listed")
    for (kind, name), calls in sorted(tests.items()):
        if kind == "calls":
            of = f" of {name}" if name else ""
            parts.append(f"{calls} test caller{'s' if calls != 1 else ''}{of}")
    # Counted once however many of the jobs a test queues.
    if starts := len(
        {r["caller"] for r in rows if r.get("test") and r["edge_type"] == "starts_job"}
    ):
        parts.append(f"{starts} test{'s that queue' if starts != 1 else ' that queues'} the job")
    if not parts:
        return None
    return "From the call graph: " + "; ".join(parts) + "."
