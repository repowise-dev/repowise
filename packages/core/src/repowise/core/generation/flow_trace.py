"""Trace one operation's steps from its entry function.

The walk keeps the callees that carry the operation and leaves out the ones
that only present it:

* **Skip filter.** A callee whose name starts with a word for printing, logging,
  styling or hinting (``print``, ``hint``, ``progress`` ...), whose name holds ``logging``
  or its like, or whose file or a folder of its own is called so, is listed as skipped, not traced, and so is a
  call made on a ``with`` line (a context manager sets up, it does not do the work).
* **Branch discounts.** Each call is classed by the block around it: always,
  conditional, loop, early return, error handler or cleanup. A call under a branch
  weighs less than one on the main path, and the discount passes to its
  descendants, so the happy path is expanded first. A handler gets one step
  and no children: the page names it as a way the operation ends.
* **Heaviest first.** Kept callees go on one priority queue by weight
  (breadth reached, divided down by fan-in, see ``flow_pages._step_weight``),
  decayed per depth, and the queue is expanded until the step cap.
* **One step per method.** A call to an interface method with one
  implementation goes on to that implementation (:attr:`FlowStep.via` keeps the
  method the code names). With several, the method is one step and lists them
  (:attr:`FlowStep.one_of`): they are alternatives, never a sequence.

Branch kinds and run order come from the caller's source lines around the
recorded call lines (:mod:`.flow_call_sites`). Without source every call counts
as ``always`` and the walk is the weight order alone.
"""

from __future__ import annotations

import heapq
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from itertools import takewhile
from pathlib import PurePosixPath
from typing import Any

from repowise.core.analysis.execution_graph import call_line_values

from .flow_call_sites import (
    CONTEXTS,
    UNPLACED,
    CallSite,
    body_of,
    call_site,
    code_only,
    source_lines,
)
from .flow_given import body_code, given_site, is_read

#: ``path -> lines``; empty when the file cannot be read.
LineReader = Callable[[str], list[str]]

MAX_STEPS = 20
MAX_DEPTH = 4
# What a function hands over runs later or not at all, so it follows what is called.
GIVEN_DISCOUNT = 0.2
# A function that hands over more than this fills a table (a router): none is a step of it.
MAX_GIVEN = 8
# A node with this many fresh callees or fewer keeps them all (a thin orchestrator).
THIN_ORCHESTRATOR = 8
# Above it, how many are kept per depth. The entry's own calls are the outline of the
# operation, so it keeps most of them; what one step further down calls is detail.
FANOUT = (16, 6, 3, 2)
DEPTH_DECAY = 0.6
BRANCH_DISCOUNT = {
    "conditional": 0.35,
    "early_exit": 0.12,
    "handler": 0.2,
    "cleanup": 0.2,
    "loop": 0.9,
}

# Callees that present, log or hint rather than do the operation's work.
# Matched against the first word of a name, a file's words and folders: generic words only.
_PLUMBING = frozenset(
    ["output", "outputs", "logger", "logging", "ui", "console", "print", "echo", "hint", "hints", "mascot", "progress", "spinner", "banner", "emoji", "width", "color", "colour", "telemetry", "tip", "tips", "display", "panel", "notice", "notices", "announce"]
)
# These say it wherever they stand in a name: ``setup_logging``, ``get_logger``.
_PLUMBING_ANYWHERE = frozenset(["logger", "logging", "mascot", "spinner", "telemetry"])
_TOKEN_SPLIT = re.compile(r"[_\W]+|(?<=[a-z])(?=[A-Z])")


@dataclass(frozen=True)
class Implementation:
    """A function a step names beside its own: a method that can answer its call, or a job."""

    symbol_id: str
    name: str
    path: str
    start_line: int | None
    end_line: int | None = None


@dataclass(frozen=True)
class FlowStep:
    """One function on the walk, with what a citation and an excerpt need."""

    symbol_id: str
    name: str
    path: str
    start_line: int | None
    end_line: int | None
    depth: int
    # Index of the step that calls this one; -1 for the root.
    parent: int
    # Line in the caller where the call happens, when the graph recorded it.
    call_line: int | None
    # always / loop / conditional / early_exit / handler / cleanup, from the caller's block.
    context: str = "always"
    # Lines where this step calls a callee the walk did not keep.
    other_calls: tuple[int, ...] = ()
    # The implementations or overrides that can run in this step's place.
    one_of: tuple[Implementation, ...] = ()
    # Whether the step's own method can answer too; an interface method cannot.
    has_body: bool = True
    # The interface or base method the code names, when this step is its one
    # implementation, or the constant that names this function.
    via: Implementation | None = None
    # How the caller reaches this step, one of :data:`RELATIONS`. Only ``calls`` reads
    # as "then it runs".
    relation: str = "calls"
    # Its place by weight among the steps of the same caller, 0 for the heaviest.
    rank: int = 0
    # The jobs it starts. A worker runs them, so none is a step because of it.
    jobs: tuple[Implementation, ...] = ()


#: ``calls``; ``passes_to``: handed over as a value, for the receiver to run;
#: ``has_method``: a method of the class the flow enters at.
RELATIONS = ("calls", "passes_to", "has_method")


def reached_by_calls(steps: Sequence[FlowStep]) -> set[int]:
    """Indexes of the steps the entry reaches by calls alone: these run as part of it."""
    reached = {0}
    for at, step in enumerate(steps):
        if step.relation == "calls" and step.parent in reached:
            reached.add(at)
    return reached


def _tokens(text: str) -> list[str]:
    return [t for t in _TOKEN_SPLIT.split(text.lower()) if t]


def _discount(site: CallSite) -> float:
    given = GIVEN_DISCOUNT if site.relation == "passes_to" else 1.0
    return BRANCH_DISCOUNT.get(site.context, 1.0) * given


def is_plumbing(attrs: dict, node: str, home: Sequence[str] = ()) -> bool:
    """Whether a callee presents or logs rather than works: what its name says, or its file.

    *home* is the path of the file the flow starts in. The folders both share say where
    the application lives, not what the callee does: ``ui/`` may hold all of a frontend.
    """
    name = attrs.get("name") or node.rsplit("::", 1)[-1]
    parts = PurePosixPath(attrs.get("file_path") or "").parts
    shared = sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], zip(parts, home, strict=False)))
    named = _tokens(name)
    words = {*named[:1], *_PLUMBING_ANYWHERE.intersection(named)}
    if own := parts[shared:]:
        words.update(_tokens(PurePosixPath(own[-1]).stem), (folder.lower() for folder in own[:-1]))
    return bool(words & _PLUMBING)


def _overload(node: str) -> str:
    """The part of a symbol id that tells one overload from another: ``#1(string)``."""
    return node.rpartition("::")[2].partition("#")[2]


def _same_overload(method: str, found: list[str]) -> tuple[str, ...]:
    """The implementations of *method* itself: the graph links overloads by name.

    Decided class by class. One whose overloads cannot be told apart keeps them all.
    """
    by_class: dict[str, list[str]] = {}
    for node in found:
        by_class.setdefault(node.rpartition("::")[0], []).append(node)
    kept: list[str] = []
    for own in by_class.values():
        same = [c for c in own if _overload(c) == _overload(method)]
        kept += same or own
    return tuple(kept)


@dataclass
class _Walk:
    """State of one trace: what is kept, how each was called, what was left out."""

    index: Any
    weight: Callable[[str], float]
    read: LineReader | None
    # The path of the file the flow starts in.
    home: tuple[str, ...]
    kept: dict[str, list[str]] = field(default_factory=dict)
    sites: dict[str, CallSite] = field(default_factory=dict)
    one_of: dict[str, tuple[str, ...]] = field(default_factory=dict)
    factor: dict[str, float] = field(default_factory=dict)
    depth: dict[str, int] = field(default_factory=dict)
    other_calls: dict[str, list[int]] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)
    source: dict[str, list[str]] = field(default_factory=dict)

    def _is_plumbing(self, node: str) -> bool:
        return is_plumbing(self.index.attrs(node), node, self.home)

    def _lines(self, node: str) -> list[str]:
        attrs = self.index.attrs(node)
        path = attrs.get("file_path") or ""
        if path not in self.source:
            lines = self.read(path) if self.read else []
            self.source[path] = source_lines(attrs.get("language"), lines)
        return self.source[path]

    def _site(self, caller: str, callee: str) -> CallSite:
        """How and when *caller* runs *callee*."""
        attrs = self.index.attrs(callee)
        names = [n for n in (attrs.get("name"), attrs.get("parent_name")) if n]
        lines = call_line_values(self.index.graph.edges[caller, callee])
        start = self.index.attrs(caller).get("start_line")
        return call_site(self._lines(caller), lines, start, names) if lines else UNPLACED

    def _dispatches(self, node: str, callee: str) -> bool:
        return self.index.graph.edges[node, callee].get("edge_type") == "dispatches_to"

    def _declares(self, node: str, callee: str) -> bool:
        """An edge between declarations, which no code runs: an override, a base class."""
        return self._dispatches(node, callee) or (
            self.index.graph.edges[node, callee].get("edge_type") in ("extends", "implements")
        )

    def _body(self, node: str) -> str:
        attrs = self.index.attrs(node)
        if lines := self._lines(node):
            return body_of(lines, attrs.get("start_line"), attrs.get("end_line"))
        return "none" if attrs.get("is_declaration") else "work"

    def _renamed(self, node: str) -> str | None:
        """The function a constant is another name of: ``const start = run as Start``."""
        attrs = self.index.attrs(node)
        if attrs.get("kind") not in ("constant", "variable"):
            return None
        named = self.index.references(node)
        lines, start = self._lines(node), attrs.get("start_line") or 0
        if len(named) != 1 or not 0 < start <= len(lines):
            return None
        target = self.index.attrs(named[0]).get("name") or ""
        value = rf"(?<![=!<>])=\s*(?:\w+\.)*{re.escape(target)}\s*(?:(?:as|satisfies)\s.*)?;?\s*$"
        text = lines[start - 1 : max(attrs.get("end_line") or start, start)]
        return named[0] if re.search(value, " ".join(map(code_only, text)).rstrip()) else None

    def has_body(self, node: str) -> bool:
        return self._body(node) != "none"

    def answer(self, method: str) -> str:
        """The method that runs when *method* is called; notes the choice when there is one."""
        method = self._renamed(method) or method
        seen = {method}
        while True:
            found = [c for c in self.index.successors(method) if self._dispatches(method, c)]
            real = _same_overload(
                method, sorted(c for c in found if c not in seen and self.has_body(c))
            )
            if len(real) != 1 or self._body(method) == "work":
                break
            method = real[0]
            seen.add(method)
        if real:
            self.one_of[method] = real
        return method

    def _placed(self, node: str) -> bool:
        """Whether *node* has its place; until a step calls it, it moves to the first that does.

        Ceiling: one whose own callees are already placed stays where it is.
        """
        return node in self.kept and not (
            self.sites[node].relation != "calls" and node not in self.other_calls
        )

    def classify(self, node: str) -> list[tuple[str, CallSite]]:
        """Fresh callees of *node* with their call site; plumbing and ``with`` are skipped."""
        # Every call that ends up in one method, by what the code names.
        calls: dict[str, list[tuple[CallSite, str]]] = {}
        for callee in self.index.successors(node):
            if self._placed(callee) or callee == node or self._declares(node, callee):
                continue
            site = self._site(node, callee)
            if site.context == "with" or self._is_plumbing(callee):
                self._skip(callee)
                continue
            runs = callee if site.on_base else self.answer(callee)
            if runs != node and not self._placed(runs):
                calls.setdefault(runs, []).append((site, callee))
        fresh = []
        for runs, found in calls.items():
            site, named = min(
                found, key=lambda c: (CONTEXTS.index(c[0].context), c[0].order, c[1])
            )
            fresh.append((runs, replace(site, named=named) if named != runs else site))
        return fresh + self._given(node, {runs for runs, _ in fresh})

    def _given(self, node: str, called: set[str]) -> list[tuple[str, CallSite]]:
        """Functions *node* hands to a call as a value, with where it does."""
        found: list[tuple[str, CallSite]] = []
        attrs, lines = self.index.attrs(node), self._lines(node)
        start, code = attrs.get("start_line") or 0, None
        for callee in self.index.references(node):
            if callee == node or callee in self.kept or callee in called:
                continue
            own = self.index.attrs(callee)
            if self._is_plumbing(callee) or is_read(self._lines(callee), own.get("start_line")):
                continue
            if code is None:
                code = body_code(lines, start, attrs.get("end_line"))
            if site := given_site(lines, code, start, own.get("name") or ""):
                found.append((callee, site))
            if len(found) > MAX_GIVEN:
                return []
        return found

    def _methods(self, root: str, taken: set[str]) -> list[tuple[str, CallSite]]:
        """The public methods of a class the flow enters at.

        A class with none, such as a Go handler type, is run by its own package: all of them.
        """
        own = [m for m in self.index.methods(root) if m not in taken]
        public = [m for m in own if self.index.attrs(m).get("visibility") in (None, "public")]
        methods = [m for m in public or own if not self._is_plumbing(m)]
        at = [self.index.attrs(m).get("start_line") or 0 for m in methods]
        return [
            (m, CallSite(None, order=(1, line, 0), relation="has_method"))
            for m, line in zip(methods, at, strict=True)
        ]

    def _skip(self, callee: str) -> None:
        name = self.index.attrs(callee).get("name") or callee.rsplit("::", 1)[-1]
        if name not in self.skipped:
            self.skipped.append(name)

    def choose(
        self, fresh: list[tuple[str, CallSite]], depth: int
    ) -> list[tuple[str, CallSite]]:
        """The callees to keep: main path first, at most one error handler."""

        def rank(item: tuple[str, CallSite]) -> tuple[float, str]:
            callee, site = item
            return -self.weight(callee) * _discount(site), callee

        fresh.sort(key=rank)
        calls = [item for item in fresh if item[1].relation != "passes_to"]
        # What is handed over takes the room calls leave beside it, never a call's.
        room = max(THIN_ORCHESTRATOR - len(calls), 0)
        given = [item for item in fresh if item[1].relation == "passes_to"][:room]
        thin = len(calls) <= THIN_ORCHESTRATOR
        fresh = sorted(calls + given, key=rank)
        # The methods of a class are no outline: fewer, so there is room for what they do.
        level = max(depth, int(any(site.relation == "has_method" for _, site in fresh)))
        keep = len(fresh) if thin else FANOUT[min(level, len(FANOUT) - 1)]
        chosen: list[tuple[str, CallSite]] = []
        handlers = 0
        for callee, site in fresh:
            if site.context == "handler":
                if handlers:
                    continue
                handlers += 1
            chosen.append((callee, site))
            if len(chosen) >= keep:
                break
        return chosen

    def expand(self, root: str) -> None:
        self.kept[root] = []
        self.sites[root] = UNPLACED
        self.factor[root] = 1.0
        self.depth[root] = 0
        heap: list[tuple[float, int, str, int]] = [(0.0, 0, root, 0)]
        counter = 0
        while heap and len(self.kept) < MAX_STEPS:
            _, _, node, depth = heapq.heappop(heap)
            if node in self.other_calls or depth != self.depth[node]:
                continue  # it moved to another place since
            # Error and interrupt exits get one step, never a subtree.
            if depth >= MAX_DEPTH or self.sites[node].context == "handler":
                continue
            fresh = self.classify(node)
            if node == root:
                fresh += self._methods(root, {c for c, _ in fresh})
            if node == root and (runs := self.answer(root)) != root:
                fresh.append((runs, replace(UNPLACED, named=root)))
            chosen = self.choose(fresh, depth)
            for callee, site in chosen:
                if len(self.kept) >= MAX_STEPS:
                    break
                counter += 1
                prio = self._keep(node, callee, site, depth + 1)
                heapq.heappush(heap, (-prio, counter, callee, depth + 1))
            taken = self.kept[node]
            self.other_calls[node] = sorted(
                {site.line for c, site in fresh if c not in taken and site.line}
            )

    def _keep(self, parent: str, callee: str, site: CallSite, depth: int) -> float:
        """Record *callee* under *parent*; return its expansion priority."""
        if callee in self.kept:  # until now handed over or a method of the class: a call is its place
            next(own for own in self.kept.values() if callee in own).remove(callee)
        self.kept[parent].append(callee)
        self.kept[callee] = []
        self.sites[callee] = site
        self.depth[callee] = depth
        self.factor[callee] = self.factor[parent] * _discount(site)
        return self.weight(callee) * self.factor[callee] * DEPTH_DECAY**depth


def trace(
    index: Any,
    root: str,
    weight: Callable[[str], float],
    make_step: Callable[..., FlowStep],
    read: LineReader | None = None,
) -> tuple[tuple[FlowStep, ...], tuple[str, ...]]:
    """The root and the callees that carry the operation, in reading order, plus skipped names.

    Chosen heaviest first, then numbered depth first with each node's callees
    in the order they run, so step N's caller is always an earlier step and the
    list reads like the code runs.
    """
    home = PurePosixPath(index.attrs(root).get("file_path") or "").parts
    walk = _Walk(index, weight, read, home)
    walk.expand(root)
    steps: list[FlowStep] = []

    def visit(node: str, depth: int, parent: int, rank: int = 0) -> None:
        site = walk.sites[node]
        # ``super().save()`` runs the base itself, whatever another call to it can run.
        one_of = () if site.on_base else walk.one_of.get(node, ())
        steps.append(
            make_step(
                node,
                depth,
                parent,
                site.line,
                context=site.context,
                other_calls=tuple(walk.other_calls.get(node, ())),
                one_of=one_of,
                has_body=not one_of or walk.has_body(node),
                via=site.named,
                relation=site.relation,
                rank=rank,
            )
        )
        here = len(steps) - 1
        by_weight = walk.kept[node]
        for child in sorted(by_weight, key=lambda c: (walk.sites[c].order, c)):
            visit(child, depth + 1, here, by_weight.index(child))

    visit(root, 0, -1)
    names = {s.name.rsplit(".", 1)[-1] for s in steps}
    return tuple(steps), tuple(n for n in walk.skipped if n not in names)
