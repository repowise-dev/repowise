"""What running a function does outside its own process, from facts already stored.

:func:`call_effects` puts two stored reads in one shape, a :class:`CallEffect` per
place: the calls and messages contract extraction found, and the database statements
of ``statement_sites``. :func:`entry_effects` walks the stored call graph from one
function to those places. Neither looks for a library call or reads a URL itself, and
nothing is stored: both inputs are kept current by an update, so the answer is too.

Ceiling: contract extraction keeps one row per file, id and role. A table's row names the
other functions that use it (:mod:`.contract_places`); two functions of one file that send
the same topic count as the first. Code at module level belongs to no
function and is in no walk.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Literal

from repowise.core.analysis.execution_graph import (
    is_excluded_execution_path,
    is_walkable_execution_edge,
)
from repowise.core.ingestion.dispatch_edges import is_constructor
from repowise.core.ingestion.external_calls import CALL_KINDS, only_declares_types
from repowise.core.ingestion.resolution_basis import LinkLevel, link_level
from repowise.core.ingestion.symbol_identity import file_of_symbol, id_segment_name
from repowise.core.persistence.batches import rows_in
from repowise.core.workspace.contract_places import rows_by_function
from repowise.core.workspace.extractors.data.names import normalize_table_name
from repowise.core.workspace.extractors.socket.dialect import is_event

#: ``requests`` an HTTP, gRPC or socket endpoint; ``sends`` a message or event;
#: ``runs`` a database function, or a statement whose verb the code does not show.
EffectKind = Literal["requests", "sends", "reads", "writes", "runs"]

_VERB_EFFECT: dict[str, EffectKind] = {
    "select": "reads",
    "join": "reads",
    "insert": "writes",
    "update": "writes",
    "upsert": "writes",
    "merge": "writes",
    "delete": "writes",
    "truncate": "writes",
}

#: How a site is read when its place lists every table it may touch: a query built and
#: not followed to its send, and a model the function's callers pass it.
_ONE_OF_MANY = frozenset({"open", "passed"})

#: The edges a call can go down. ``method_implements`` and ``extends`` point from an
#: implementation up to its base, and the base's ``dispatches_to`` leads back down to
#: every other implementation, so following them reaches code the call never runs.
_FORWARD_EDGE_TYPES = ("calls", "dispatches_to", "framework_binds")

#: A call that builds an object is stored as a call of the class; this leads from there
#: to the constructor it runs.
_MEMBER_EDGE_TYPE = "has_method"

#: Functions one walk visits. Past it the answer says how many it left.
MAX_FUNCTIONS = 1000

_LEVEL_RANK: dict[LinkLevel, int] = {"proven": 0, "unmeasured": 1, "guess": 2}


@dataclass(frozen=True)
class CallEffect:
    """One place in the code that reaches outside the process."""

    symbol_id: str
    effect: EffectKind
    #: A contract id, ``data::<table>`` or ``function::<name>``; None when the name is
    #: only known at run time.
    ref: str | None
    line: int
    #: How it was read: the contract's ``origin``, or the statement site's ``via``.
    origin: str | None


@dataclass(frozen=True)
class ReachedEffect:
    """One effect of an entry point, at its nearest place."""

    effect: CallEffect
    #: Calls between the entry point and the function holding it; 0 in the entry itself.
    hops: int
    #: The weakest link on the way; None at 0 hops, where there is none.
    level: LinkLevel | None
    #: Other places on the walk with the same effect on the same ref.
    more_places: int = 0


@dataclass
class EntryEffects:
    """The effects one walk reached, and what it did not follow."""

    effects: list[ReachedEffect] = field(default_factory=list)
    functions: int = 0
    #: Walked functions by file suffix, so a reader can say which languages it covered.
    suffixes: Counter[str] = field(default_factory=Counter)
    #: Functions called past the depth limit or the function cap.
    beyond_depth: int = 0
    beyond_cap: int = 0
    #: Functions reached only through a guessed link, not walked.
    guessed: int = 0
    #: Functions called in test, example or excluded files, not walked.
    skipped: int = 0
    #: Places on the walk that send a statement whose table the code does not settle.
    unnamed_statements: int = 0
    #: ``{package: functions on the walk that call it}``.
    packages: Counter[str] = field(default_factory=Counter)


def _contract_effect(contract: Mapping[str, Any]) -> EffectKind | None:
    """What the function holding *contract* does, or None for an end that only receives."""
    kind, role = contract.get("contract_type"), contract.get("role")
    meta = contract.get("meta") or {}
    if kind == "http":
        return "requests" if role == "consumer" else None
    if kind == "grpc":
        # A wildcard names a client that is held or registered, not a call on it.
        wildcard = str(contract.get("contract_id") or "").endswith("/*")
        return "requests" if role == "consumer" and not wildcard else None
    if kind == "topic":
        return "sends" if role == "provider" else None
    if kind == "socket":
        if is_event(meta):
            return "sends" if role == "provider" else None
        return "requests" if role == "consumer" else None
    if kind == "data":
        return _VERB_EFFECT.get(meta.get("verb") or "", "runs") if role == "consumer" else None
    return None


def _statement_effects(statements: Iterable[Any]) -> list[CallEffect]:
    """The effects of *statements*, one per place that may touch one of several tables."""
    held = [site for site in statements if site.symbol_id is not None]
    choices: dict[tuple[str, int], set[str | None]] = defaultdict(set)
    for site in held:
        if site.via in _ONE_OF_MANY:
            choices[site.symbol_id, site.line].add(site.name)
    out: list[CallEffect] = []
    unnamed: set[tuple[str, int]] = set()
    for site in held:
        ref: str | None = None
        place = (site.symbol_id, site.line)
        if site.via in _ONE_OF_MANY and len(choices[place]) > 1:
            if place in unnamed:
                continue
            unnamed.add(place)
        elif site.name is not None:
            prefix = "function" if site.target == "function" else "data"
            raw = f"{site.schema_name}.{site.name}" if site.schema_name else site.name
            # Spelled as the data contract of the same table spells it.
            ref = f"{prefix}::{normalize_table_name(raw) or raw}"
        effect = _VERB_EFFECT.get(site.verb or "", "runs")
        out.append(CallEffect(site.symbol_id, effect, ref, site.line, site.via))
    return out


def call_effects(
    contracts: Iterable[Mapping[str, Any]], statements: Iterable[Any]
) -> list[CallEffect]:
    """Every effect of *contracts* (stored rows) and *statements* that a function holds.

    A statement site says more than a data contract, so a contract adds a table only to
    a function no statement names it for (the languages ``statement_sites`` does not read).
    A place that may send a statement on one of several tables names none of them.
    """
    out = _statement_effects(statements)
    named = {(effect.symbol_id, effect.ref) for effect in out}
    for contract in (row for stored in contracts for row in rows_by_function(stored)):
        symbol_id, ref = contract.get("symbol_id"), contract.get("contract_id")
        effect_kind = _contract_effect(contract)
        if not symbol_id or effect_kind is None or (symbol_id, ref) in named:
            continue
        out.append(
            CallEffect(
                symbol_id, effect_kind, ref, contract.get("line") or 0, contract.get("origin")
            )
        )
    return out


def _forward_edges(repo_id: str) -> Any:
    """The edges a walk may go down, with the language of the calling side."""
    from sqlalchemy import select

    from repowise.core.persistence.models import GraphEdge, GraphNode

    return (
        select(
            GraphEdge.source_node_id,
            GraphEdge.target_node_id,
            GraphEdge.edge_type,
            GraphEdge.resolution_origin,
            GraphEdge.confidence,
            GraphNode.language,
        )
        .outerjoin(
            GraphNode,
            (GraphNode.repository_id == GraphEdge.repository_id)
            & (GraphNode.node_id == GraphEdge.source_node_id),
        )
        .where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.edge_type.in_((*_FORWARD_EDGE_TYPES, _MEMBER_EDGE_TYPE)),
        )
    )


def _runs_no_code(edge: Any) -> bool:
    """Whether *edge* joins a class to a member that building it does not run."""
    if edge.edge_type != _MEMBER_EDGE_TYPE:
        return False
    name = id_segment_name(edge.target_node_id.rpartition("::")[2])
    return not is_constructor(name, edge.source_node_id, edge.language)


def _weakest(edge: Any, before: LinkLevel | None) -> LinkLevel:
    """The weakest link of a path *before* that goes on over *edge*; "guess" ends it."""
    if edge.edge_type == _MEMBER_EDGE_TYPE:
        return before or "proven"
    level = link_level(edge.resolution_origin, edge.language)
    if not is_walkable_execution_edge(edge.edge_type, edge.resolution_origin, edge.confidence):
        return "guess"
    return level if before is None else max(level, before, key=_LEVEL_RANK.__getitem__)


async def _walk(
    session: Any,
    repo_id: str,
    entry: str,
    max_depth: int,
    excluded: Callable[[str], bool],
    result: EntryEffects,
) -> dict[str, tuple[int, LinkLevel | None]]:
    """``{function: (hops, weakest link)}``, breadth first, the best link at each depth."""
    from repowise.core.persistence.models import GraphEdge

    reached: dict[str, tuple[int, LinkLevel | None]] = {entry: (0, None)}
    guessed: set[str] = set()
    skipped: set[str] = set()
    # Asked about a sample, its own callees are samples too.
    in_sample = is_excluded_execution_path(file_of_symbol(entry))

    def left_out(node_id: str) -> bool:
        sample = not in_sample and is_excluded_execution_path(file_of_symbol(node_id))
        return sample or excluded(node_id)

    frontier = [entry]
    query = _forward_edges(repo_id)
    for hops in range(1, max_depth + 2):
        found: dict[str, LinkLevel] = {}
        for edge in await rows_in(session, query, GraphEdge.source_node_id, frontier):
            target = edge.target_node_id
            if target in reached or _runs_no_code(edge):
                continue
            if left_out(target):
                if hops <= max_depth:
                    skipped.add(target)
                continue
            level = _weakest(edge, reached[edge.source_node_id][1])
            if level == "guess":
                guessed.add(target)
            elif target not in found or _LEVEL_RANK[level] < _LEVEL_RANK[found[target]]:
                found[target] = level
        if hops > max_depth:
            result.beyond_depth = len(found)
            break
        # Proven first, then by id, so a capped walk keeps the same functions every time.
        frontier = sorted(found, key=lambda t: (_LEVEL_RANK[found[t]], t))
        room = MAX_FUNCTIONS - len(reached)
        result.beyond_cap = max(0, len(frontier) - room)
        frontier = frontier[:room]
        reached.update((target, (hops, found[target])) for target in frontier)
        if not frontier or result.beyond_cap:
            break
    result.guessed = len(guessed - reached.keys())
    result.skipped = len(skipped)
    return reached


async def entry_effects(
    session: Any,
    repo_id: str,
    entry: str,
    contracts_for: Callable[[str], Iterable[Mapping[str, Any]]],
    *,
    max_depth: int = 8,
    excluded: Callable[[str], bool] = lambda _node_id: False,
) -> EntryEffects:
    """What running *entry* (a function's node id) does, nearest first.

    *contracts_for* gives the repository's stored contract rows of one symbol id.
    Guessed links are counted and not walked.
    """
    from sqlalchemy import select

    from repowise.core.persistence.models import ExternalCallSiteRow, StatementSiteRow

    result = EntryEffects()
    reached = await _walk(session, repo_id, entry, max_depth, excluded, result)
    symbols = list(reached)
    result.functions = len(symbols)
    result.suffixes = Counter(PurePosixPath(file_of_symbol(s)).suffix.lower() for s in symbols)

    statements = await rows_in(
        session,
        select(
            StatementSiteRow.symbol_id,
            StatementSiteRow.target,
            StatementSiteRow.schema_name,
            StatementSiteRow.name,
            StatementSiteRow.verb,
            StatementSiteRow.via,
            StatementSiteRow.line,
        ).where(StatementSiteRow.repository_id == repo_id),
        StatementSiteRow.symbol_id,
        symbols,
    )
    calls = await rows_in(
        session,
        select(ExternalCallSiteRow.package, ExternalCallSiteRow.caller_symbol_id)
        .where(
            ExternalCallSiteRow.repository_id == repo_id,
            ExternalCallSiteRow.kind.in_(sorted(CALL_KINDS)),
        )
        .distinct(),
        # By file, which the table's key starts with; it has no index on the caller.
        ExternalCallSiteRow.file_path,
        {file_of_symbol(s) for s in symbols},
    )
    result.packages = Counter(
        package
        for package, caller in calls
        if caller in reached and not only_declares_types(package)
    )

    nearest: dict[tuple[str, str], tuple[tuple[int, int, str, int], ReachedEffect]] = {}
    # A helper called with one table by several callers has a row for each, at one place.
    places: dict[tuple[str, str], set[tuple[str, int]]] = defaultdict(set)
    contracts = (c for symbol in symbols for c in contracts_for(symbol))
    for found in call_effects(contracts, statements):
        if found.ref is None:
            result.unnamed_statements += 1
            continue
        hops, level = reached[found.symbol_id]
        key = (found.effect, found.ref)
        places[key].add((found.symbol_id, found.line))
        rank = (hops, _LEVEL_RANK[level] if level else 0, found.symbol_id, found.line)
        if key not in nearest or rank < nearest[key][0]:
            nearest[key] = (rank, ReachedEffect(found, hops, level))
    result.effects = [
        ReachedEffect(row.effect, row.hops, row.level, len(places[key]) - 1)
        for key, (_rank, row) in sorted(nearest.items(), key=lambda kv: kv[1][0])
    ]
    return result


__all__ = [
    "MAX_FUNCTIONS",
    "CallEffect",
    "EffectKind",
    "EntryEffects",
    "ReachedEffect",
    "call_effects",
    "entry_effects",
]
