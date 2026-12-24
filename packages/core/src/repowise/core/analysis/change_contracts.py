"""Symbol-level contract impact: which symbols a change altered, and who calls them.

File-level reach (:mod:`repowise.core.analysis.pr_blast`) answers "which files
import the files you touched". That is a file-altitude answer to a
symbol-altitude question: importing a module says nothing about whether the
*function whose signature changed* is the one being called. This module answers
the narrower question, and the two are kept distinct on purpose:

* contract impact -- which changed symbols affect callers (here);
* PR blast radius -- file-level structural reach, ownership, and test gaps.

The algorithm:

1. Diff a base parse against a head parse per changed file, classifying every
   symbol as added / removed / signature-changed / body-changed. A signature
   change also carries what it does to a caller
   (:mod:`repowise.core.analysis.signature_effect`).
2. Walk the graph's ``calls`` edges to collect each changed symbol's callers,
   partitioned into inside-change (already under review) and outside-change,
   and the outside ones again into tests and production code.
3. Production callers outside the change of a *removed* symbol, or of a
   signature change that is not known to be safe, are the finding.

Everything here is deterministic set/graph work over data the caller already
holds. No SQL, no network, no LLM.

Two honesty constraints shape the output:

* A symbol whose signature is unchanged and whose line range does not overlap
  the change's added lines is not reported at all. The base parse may come from
  the last indexed snapshot rather than the change's true base, and a snapshot
  can be many commits behind -- without the added-line gate, every symbol that
  drifted since indexing would be blamed on this change.
* ``callers_total`` is the uncapped count. A surface may cap the rendered list,
  but the number never lies about how many there are.

Core returns the full population: ``callers_per_symbol`` defaults to ``None``
(uncapped). Capping is surface policy, and a surface that needs a cap passes it
explicitly rather than reimplementing the walk.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import Any

from repowise.core.ingestion.symbol_identity import file_of_symbol

from ..ingestion.models import EXTENSION_TO_LANGUAGE
from ..ingestion.resolution_basis import link_level, supports_claim
from ..test_paths import is_unambiguous_test_path
from .signature_effect import (
    EFFECT_BREAKING,
    EFFECT_COMPATIBLE,
    EFFECT_NONE,
    EFFECT_UNKNOWN,
    SignatureEffect,
    classify_signature_change,
)

# Symbol kinds worth reporting on. Constants and variables produce enormous,
# low-signal churn (every literal edit reads as a "signature change"), and the
# call graph does not resolve calls *to* them anyway.
REPORTED_KINDS = frozenset(
    {"function", "method", "class", "interface", "trait", "struct", "impl", "enum"}
)

#: Classification values for :attr:`SymbolContractChange.change`.
CHANGE_ADDED = "added"
CHANGE_REMOVED = "removed"
CHANGE_SIGNATURE = "signature"
CHANGE_BODY = "body"


@dataclass(frozen=True, slots=True)
class SymbolFacts:
    """The subset of a parsed symbol this module compares on."""

    symbol_id: str
    name: str
    kind: str
    signature: str
    start_line: int
    end_line: int
    #: Every declaration's signature under this id, overloads of one arity included.
    signatures: tuple[str, ...] = ()


@dataclass
class SymbolContractChange:
    """One symbol the change altered, with its resolved callers.

    ``outside_callers`` holds symbol ids (``path::Name``) of callers whose file
    is not part of this change -- the ones nobody is currently reviewing --
    production callers first. ``outside_test_callers`` and
    ``outside_production_callers`` split the same population, under the same cap.
    A caller counts as a test only when its path leaves no doubt; an ambiguous
    one counts as production, so the doubt surfaces the finding.
    """

    file: str
    name: str
    symbol_id: str
    kind: str
    change: str
    start_line: int
    end_line: int
    outside_callers: list[str] = field(default_factory=list)
    inside_caller_count: int = 0
    callers_total: int = 0
    outside_callers_total: int = 0
    outside_test_callers: list[str] = field(default_factory=list)
    outside_production_callers: list[str] = field(default_factory=list)
    outside_production_callers_total: int = 0
    #: How many of those were matched by name alone (a ``guess`` link); listed last.
    outside_production_guessed_total: int = 0
    #: What the change does to a caller: ``compatible`` | ``breaking`` |
    #: ``unknown``. ``None`` unless ``change`` is a signature change. A change
    #: that reads ``none`` (same contract, different text) is not reported as a
    #: signature change at all.
    signature_effect: str | None = None
    #: The specific difference, naming the parameter.
    signature_reason: str | None = None

    @property
    def is_breaking(self) -> bool:
        """A contract change reaching production code nobody in this change is looking at.

        Body-only changes are excluded on purpose: the caller's contract still
        holds, so listing its callers is noise. Added symbols have no prior
        callers by construction. A signature change known to be safe is not a
        break, while ``unknown`` still is. Test callers alone are not enough: a
        break they witness is reported by those tests failing.
        """
        if self.change not in (CHANGE_REMOVED, CHANGE_SIGNATURE):
            return False
        if self.signature_effect in (EFFECT_NONE, EFFECT_COMPATIBLE):
            return False
        return bool(self.outside_production_callers)


@dataclass
class ContractImpact:
    """The typed result of one contract-impact analysis."""

    changes: list[SymbolContractChange] = field(default_factory=list)
    #: ``available`` | ``partial`` | ``unavailable`` | ``degraded`` | ``unsupported``.
    status: str = "available"
    reason: str | None = None
    # True when the base side came from the last indexed snapshot rather than
    # the change's true base commit -- the comparison is then against whatever
    # was indexed, which may be several commits behind. Renderers say so.
    base_is_snapshot: bool = False

    @property
    def breaking(self) -> list[SymbolContractChange]:
        return [c for c in self.changes if c.is_breaking]

    def is_empty(self) -> bool:
        return not self.changes


def symbol_index(
    parsed: Any, changed_set: set[str] | None = None, kinds: frozenset[str] = REPORTED_KINDS
) -> dict[str, dict[str, SymbolFacts]]:
    """``{file_path: {symbol_id: SymbolFacts}}`` from either shape of parse.

    Accepts both live ``ParsedFile``-shaped objects and the plain dicts in a
    ``parsed_files.json`` artifact, so the same index builder serves the head
    parse, the base parse, and a snapshot fallback. Unknown or malformed rows
    are skipped rather than raised on: this feeds advisory evidence, and one bad
    row must not cost the whole analysis.

    Keyed by ``symbol_id`` rather than the bare name: a file commonly holds
    several classes with like-named methods (``login``, ``validate``, ``to_dict``),
    and a name key silently keeps only the last one, hiding every change to the
    earlier ones. The id is also what :func:`caller_index` and
    :func:`_with_callers` use, so base and head now pair on the same key the
    call graph does.
    """
    out: dict[str, dict[str, SymbolFacts]] = {}
    for pf in parsed or []:
        info = pf.get("file_info") if isinstance(pf, dict) else getattr(pf, "file_info", None)
        if info is None:
            continue
        path = info.get("path") if isinstance(info, dict) else getattr(info, "path", None)
        if not path:
            continue
        if changed_set is not None and path not in changed_set:
            continue
        symbols = pf.get("symbols") if isinstance(pf, dict) else getattr(pf, "symbols", None)
        bucket: dict[str, SymbolFacts] = {}
        for sym in symbols or []:
            facts = _facts(sym, path, kinds)
            if facts is not None:
                # Same-arity overloads in one class share an id -- Java and C#
                # register a parameter-count discriminator, so ``foo(int)`` and
                # ``foo(String)`` stay one node -- so the last one stands for
                # them, with every one's signature.
                before = bucket.get(facts.symbol_id)
                both = (*before.signatures, facts.signature) if before else (facts.signature,)
                bucket[facts.symbol_id] = replace(facts, signatures=both)
        if bucket:
            out[path] = bucket
    return out


#: Signature effects from the mildest to the worst.
_EFFECTS = (EFFECT_NONE, EFFECT_COMPATIBLE, EFFECT_UNKNOWN, EFFECT_BREAKING)


def _signature_effect(prior: SymbolFacts, now: SymbolFacts, lang: str | None) -> Any:
    """What became of the signatures under one id, ``None`` for nothing. Each
    one gone is read against the one that serves its calls best, and the worst
    of them counts: with ``f(String)`` deleted beside ``f(int)``, its calls break."""
    worst = None
    for old in prior.signatures:
        if old in now.signatures:
            continue
        found = min(
            (classify_signature_change(old, new, lang, now.kind) for new in now.signatures),
            key=lambda e: _EFFECTS.index(e.effect),
        )
        if worst is None or _EFFECTS.index(found.effect) > _EFFECTS.index(worst.effect):
            worst = found
    return None if worst is None or worst.effect == EFFECT_NONE else worst


def _facts(sym: Any, path: str, kinds: frozenset[str]) -> SymbolFacts | None:
    get = sym.get if isinstance(sym, dict) else lambda k, d=None: getattr(sym, k, d)
    name = get("name")
    kind = str(get("kind") or "")
    if not name or kind not in kinds:
        return None
    # A method's qualified id carries its class ("f.py::Cls::method"); the
    # graph's call edges are keyed on that id, so prefer the parser's own id.
    symbol_id = str(get("id") or f"{path}::{name}")
    try:
        start = int(get("start_line") or 0)
        end = int(get("end_line") or 0)
    except (TypeError, ValueError):
        return None
    return SymbolFacts(
        symbol_id=symbol_id,
        name=str(name),
        kind=kind,
        signature=str(get("signature") or ""),
        start_line=start,
        end_line=end,
    )


def caller_index(graph: dict) -> dict[str, list[str]]:
    """``{callee_symbol_id: [caller_symbol_id, ...]}`` from the graph's ``calls`` edges.

    A node-link graph holds one node per file *and* one per extracted symbol,
    with ``edge_type`` on every edge. Only ``calls`` edges are read here;
    ``imports`` edges are file-level reach's business. Edges written by an
    indexer old enough to predate ``edge_type`` are accepted when both endpoints
    look like symbol ids, so an old snapshot degrades to fewer callers rather
    than to none.
    """
    index: dict[str, list[str]] = {}
    for src, tgt, _origin in _call_links(graph):
        index.setdefault(tgt, []).append(src)
    return index


def _call_links(graph: dict) -> Iterator[tuple[str, str, str | None]]:
    """``(caller id, callee id, resolution origin)`` of the calls a claim may rest on."""
    for edge in graph.get("links") or graph.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        src, tgt = edge.get("source"), edge.get("target")
        if src is None or tgt is None:
            continue
        src, tgt = str(src), str(tgt)
        edge_type = edge.get("edge_type") or edge.get("type")
        if edge_type is None:
            if "::" not in src or "::" not in tgt:
                continue
        elif edge_type != "calls":
            continue
        origin = edge.get("resolution_origin")
        if supports_claim(origin, src):
            yield src, tgt, origin


def _overlaps(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    lo, hi = (start, end) if start <= end else (end, start)
    return any(lo <= b and a <= hi for a, b in ranges)


def analyze_contract_impact(
    *,
    graph: dict,
    base_parsed: Any,
    head_parsed: Any,
    changed_set: set[str],
    added_ranges_by_file: dict[str, list[tuple[int, int]]],
    base_is_snapshot: bool = False,
    callers_per_symbol: int | None = None,
    removal_only_kinds: frozenset[str] = frozenset(),
) -> ContractImpact:
    """Classify each changed symbol and resolve its callers.

    ``base_parsed`` / ``head_parsed`` are lists of ``ParsedFile``-shaped objects
    or of ``parsed_files.json`` rows (mixed is fine). Only files in
    ``changed_set`` are compared -- a symbol in an untouched file cannot have
    been changed here.

    ``callers_per_symbol`` caps the rendered ``outside_callers`` list. It
    defaults to ``None`` (the full population); ``callers_total`` and
    ``outside_callers_total`` are computed before any cap bites.

    ``removal_only_kinds`` are kinds beside :data:`REPORTED_KINDS` whose removal
    is reported and nothing else: every edit of a constant's value reads as a
    signature change.
    """
    kinds = REPORTED_KINDS | removal_only_kinds
    base = symbol_index(base_parsed, changed_set, kinds)
    head = symbol_index(head_parsed, changed_set, kinds)
    callers = caller_index(graph)
    guessed = {(s, t) for s, t, origin in _call_links(graph) if link_level(origin) == "guess"}

    changes: list[SymbolContractChange] = []
    for path in sorted(changed_set):
        base_syms = base.get(path, {})
        head_syms = head.get(path, {})
        if not base_syms and not head_syms:
            continue
        ranges = added_ranges_by_file.get(path, [])

        # Head and base pair by symbol id (see :func:`symbol_index`), so a method
        # moved between classes reads as removed + added rather than as an edit
        # to whichever same-named method sits in that class.
        for symbol_id, facts in sorted(head_syms.items()):
            if facts.kind in removal_only_kinds:
                continue
            prior = base_syms.get(symbol_id)
            # The text may move and the contract not: that falls through to the
            # body check, so only a real edit inside the symbol is reported.
            effect = None if prior is None else _signature_effect(prior, facts, _language(path))
            if prior is None:
                # A file with no base side at all (added by this change, or
                # missing from the snapshot) would otherwise report every symbol
                # as "added" -- true but useless. Only report added symbols when
                # there IS a base side to have added them to.
                if not base_syms:
                    continue
                change = CHANGE_ADDED
            elif effect is not None:
                change = CHANGE_SIGNATURE
            elif _overlaps(facts.start_line, facts.end_line, ranges):
                change = CHANGE_BODY
            else:
                continue
            changes.append(
                _with_callers(
                    path, facts, change, callers, guessed, changed_set, callers_per_symbol, effect
                )
            )

        for symbol_id, facts in sorted(base_syms.items()):
            now = head_syms.get(symbol_id)
            # A function that became a value is gone as a function.
            became_value = now is not None and (
                now.kind in removal_only_kinds and facts.kind not in removal_only_kinds
            )
            if now is None or became_value:
                changes.append(
                    _with_callers(
                        path,
                        facts,
                        CHANGE_REMOVED,
                        callers,
                        guessed,
                        changed_set,
                        callers_per_symbol,
                    )
                )

    changes.sort(key=_rank)
    return ContractImpact(
        changes=changes,
        status="available",
        reason=None,
        base_is_snapshot=base_is_snapshot,
    )


_CHANGE_ORDER = {CHANGE_REMOVED: 0, CHANGE_SIGNATURE: 1, CHANGE_ADDED: 2, CHANGE_BODY: 3}


def _rank(c: SymbolContractChange) -> tuple:
    """Breaking changes first, then by how much production code they reach."""
    return (
        not c.is_breaking,
        _CHANGE_ORDER.get(c.change, 9),
        -c.outside_production_callers_total,
        -c.outside_callers_total,
        c.file,
        c.name,
    )


def _with_callers(
    path: str,
    facts: SymbolFacts,
    change: str,
    callers: dict[str, list[str]],
    guessed: set[tuple[str, str]],
    changed_set: set[str],
    cap: int | None,
    effect: SignatureEffect | None = None,
) -> SymbolContractChange:
    inside = 0
    tests: list[str] = []
    production: list[str] = []
    for caller in callers.get(facts.symbol_id, ()):
        caller_file = file_of_symbol(caller)
        if caller_file in changed_set:
            inside += 1
        elif is_unambiguous_test_path(caller_file):
            tests.append(caller)
        else:
            production.append(caller)
    name_only = {c for c in callers.get(facts.symbol_id, ()) if (c, facts.symbol_id) in guessed}
    # A guess after every resolved caller, so a surface cap drops guesses first.
    tests.sort(key=lambda c: (c in name_only, c))
    production.sort(key=lambda c: (c in name_only, c))
    # Production first, so a surface cap can never keep only tests.
    outside = production + tests
    return SymbolContractChange(
        file=path,
        name=facts.name,
        symbol_id=facts.symbol_id,
        kind=facts.kind,
        change=change,
        start_line=facts.start_line,
        end_line=facts.end_line,
        outside_callers=outside[:cap],
        inside_caller_count=inside,
        callers_total=inside + len(outside),
        outside_callers_total=len(outside),
        outside_test_callers=tests[:cap],
        outside_production_callers=production[:cap],
        outside_production_callers_total=len(production),
        outside_production_guessed_total=sum(c in name_only for c in production),
        signature_effect=effect.effect if effect else None,
        signature_reason=effect.reason if effect else None,
    )


def _language(path: str) -> str | None:
    return EXTENSION_TO_LANGUAGE.get(PurePosixPath(path).suffix.lower())


def unavailable_contract_impact(reason: str) -> ContractImpact:
    """An honest empty result when the inputs for this lane were not supplied."""
    return ContractImpact(changes=[], status="unavailable", reason=reason)
