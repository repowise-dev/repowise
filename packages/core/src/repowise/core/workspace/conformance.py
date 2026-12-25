"""Architecture conformance — check declared dependency rules + find cycles.

A team declares, in ``.repowise-workspace.yaml``, which services are *allowed* to
depend on which others (``frontend !-> db``, ``* !-> legacy-payments``). This
module checks those rules against the structural edges of the system graph and
reports every violating dependency, and — together with
:mod:`repowise.core.workspace.cycles` — assembles the workspace's architecture
governance report (violations + dependency cycles).

**Rule vocabulary.** A rule's ``source`` / ``target`` are *matchers* resolved
against service nodes by a small registry (the D10 / PR #505 plugin shape — a new
matcher form is a decorated resolver, never an ``if/elif``):

* ``"*"`` — any service.
* ``"tag:<name>"`` — every service whose repo carries that tag (tags are declared
  on each ``RepoEntry`` and inherited by its service nodes).
* any other string — a glob matched against the node id, repo alias, and display
  name, so ``"frontend"`` matches a repo and ``"api::*"`` a specific service.

A rule with ``allow=False`` (the default) is a *deny* rule: a structural
dependency from a matching source to a matching target is a violation. A rule
with ``allow=True`` is an *exception* that whitelists an otherwise-denied edge
(deny ``* !-> db`` but allow ``migrations -> db``).

**Structural edges only.** Conformance is about real dependencies; behavioral
co-change edges are never evaluated.

Pure and I/O-free except the thin ``save`` / ``load`` helpers and the
``run_conformance_check`` orchestrator at the bottom.
"""

from __future__ import annotations

import json
import logging
import posixpath
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from repowise.core.empty_matchers import (
    Matcher,
    MatcherCheck,
    Renaming,
    check_matchers,
    is_pattern,
    listed,
)
from repowise.core.fsutils import atomic_write_text
from repowise.core.workspace.config import (
    WORKSPACE_DATA_DIR,
    ConformanceRule,
    WorkspaceConfig,
    ensure_workspace_data_dir,
)
from repowise.core.workspace.cycles import DependencyCycle, detect_cycles
from repowise.core.workspace.graph_evidence import graph_evidence
from repowise.core.workspace.system_graph import SystemGraph, SystemNode

_log = logging.getLogger("repowise.workspace.conformance")

# ---------------------------------------------------------------------------
# Constants (single source of truth)
# ---------------------------------------------------------------------------

CONFORMANCE_FILENAME = "conformance.json"

#: A rule violation always reads as an error; cycles read as a warning by default
#: (a cycle is a smell, a denied dependency is an explicit policy breach).
SEVERITY_VIOLATION = "violation"

#: What a stored report says of the names in the rules.
MATCHER_KEYS = ("empty_matchers", "matchers_not_checked", "renamed_matchers")


# ---------------------------------------------------------------------------
# Matcher resolver registry (plugin shape — add a form = add a resolver)
# ---------------------------------------------------------------------------

#: A compiled matcher: does this node match, given the repo→tags map?
MatcherPredicate = Callable[[SystemNode, dict[str, list[str]]], bool]

#: A resolver inspects a raw matcher string and returns a predicate if it owns
#: that form, else ``None`` so the next resolver gets a turn.
MatcherResolver = Callable[[str], "MatcherPredicate | None"]

_MATCHER_RESOLVERS: list[MatcherResolver] = []


def matcher_resolver(fn: MatcherResolver) -> MatcherResolver:
    """Register a matcher-string resolver. First to claim a form wins."""
    _MATCHER_RESOLVERS.append(fn)
    return fn


@matcher_resolver
def _wildcard_matcher(raw: str) -> MatcherPredicate | None:
    """``"*"`` matches every service."""
    if raw.strip() == "*":
        return lambda node, tags_by_repo: True
    return None


@matcher_resolver
def _tag_matcher(raw: str) -> MatcherPredicate | None:
    """``"tag:<name>"`` matches services whose repo carries that tag."""
    prefix = "tag:"
    if not raw.startswith(prefix):
        return None
    tag = raw[len(prefix) :].strip()

    def _match(node: SystemNode, tags_by_repo: dict[str, list[str]]) -> bool:
        return tag in tags_by_repo.get(node.repo, [])

    return _match


@matcher_resolver
def _glob_matcher(raw: str) -> MatcherPredicate | None:
    """Fallback: glob the node id, repo alias, and display name.

    Always claims the string, so it must stay registered last. A bare alias
    (``"frontend"``) matches the repo and its nodes; a pattern (``"api::*"``)
    targets a specific service.
    """
    pattern = raw.strip()

    def _match(node: SystemNode, tags_by_repo: dict[str, list[str]]) -> bool:
        return (
            fnmatchcase(node.id, pattern)
            or fnmatchcase(node.repo, pattern)
            or fnmatchcase(node.name, pattern)
        )

    return _match


def compile_matcher(raw: str) -> MatcherPredicate:
    """Compile a matcher string to a predicate via the resolver registry."""
    for resolver in _MATCHER_RESOLVERS:
        predicate = resolver(raw)
        if predicate is not None:
            return predicate
    # Unreachable while the glob fallback is registered; defensive only.
    raise ValueError(f"No matcher resolver claimed: {raw!r}")


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class ConformanceViolation:
    """A structural dependency that a deny rule forbids."""

    rule_source: str  # the rule's source matcher
    rule_target: str  # the rule's target matcher
    rule_description: str
    source: str  # offending node id (depends on target)
    source_name: str
    target: str  # node id depended upon
    target_name: str
    edge_id: str
    edge_kind: str
    severity: str = SEVERITY_VIOLATION

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_source": self.rule_source,
            "rule_target": self.rule_target,
            "rule_description": self.rule_description,
            "source": self.source,
            "source_name": self.source_name,
            "target": self.target,
            "target_name": self.target_name,
            "edge_id": self.edge_id,
            "edge_kind": self.edge_kind,
            "severity": self.severity,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ConformanceViolation:
        return cls(
            rule_source=data.get("rule_source", ""),
            rule_target=data.get("rule_target", ""),
            rule_description=data.get("rule_description", ""),
            source=data.get("source", ""),
            source_name=data.get("source_name", ""),
            target=data.get("target", ""),
            target_name=data.get("target_name", ""),
            edge_id=data.get("edge_id", ""),
            edge_kind=data.get("edge_kind", ""),
            severity=data.get("severity", SEVERITY_VIOLATION),
        )


@dataclass
class ConformanceReport:
    """The workspace's architecture governance result: violations + cycles.

    ``generated_at`` is ``None`` until the check actually runs. That is the
    difference between "no violations were found" and "nothing looked", and a
    report with zero violations means nothing without it.
    """

    version: int = 1
    generated_at: str | None = None
    rules_evaluated: int = 0
    violations: list[ConformanceViolation] = field(default_factory=list)
    cycles: list[DependencyCycle] = field(default_factory=list)
    #: True cycle count before :data:`cycles.MAX_CYCLES` capped ``cycles``.
    total_cycles: int = 0
    #: True when the enumeration budget stopped the count: ``total_cycles`` is
    #: then a lower bound ("at least N"), not the exact total.
    total_capped: bool = False
    #: :func:`.graph_evidence.graph_evidence` of the checked graph, as a dict.
    #: None on a report written before evidence was recorded.
    evidence: dict[str, Any] | None = None
    #: The rule matchers that cover no service, as a dict. None on a report written
    #: before they were looked for.
    matchers: dict[str, Any] | None = None

    @property
    def cycles_determined(self) -> bool | None:
        """False when the graph had too little evidence for "no cycles" to mean anything.

        None when the report predates the evidence record, so it cannot say.
        """
        return None if self.evidence is None else bool(self.evidence.get("determined"))

    @property
    def has_findings(self) -> bool:
        return bool(self.violations or self.cycles)

    @property
    def ran(self) -> bool:
        """Whether this report is the result of an actual check."""
        return bool(self.generated_at)

    @property
    def violating_repos(self) -> list[str]:
        repos: set[str] = set()
        for v in self.violations:
            repos.add(v.source.split("::", 1)[0])
            repos.add(v.target.split("::", 1)[0])
        return sorted(repos)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "generated_at": self.generated_at,
            "rules_evaluated": self.rules_evaluated,
            "violations": [v.to_dict() for v in self.violations],
            "cycles": [c.to_dict() for c in self.cycles],
            "violation_count": len(self.violations),
            # ``cycle_count`` is what the report lists; ``total_cycles`` is how
            # many exist. They differ only when MAX_CYCLES truncated the list.
            "cycle_count": len(self.cycles),
            "total_cycles": self.total_cycles or len(self.cycles),
            "total_capped": self.total_capped,
            "violating_repos": self.violating_repos,
            "cycles_determined": self.cycles_determined,
            "evidence": self.evidence,
            **(self.matchers or dict.fromkeys(MATCHER_KEYS)),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ConformanceReport:
        cycles = [DependencyCycle.from_dict(c) for c in data.get("cycles", [])]
        # Artifacts written before the check was clocked carry ``""``. There is
        # no way to tell those from never-ran, so they read as never-ran — the
        # next update rewrites them with a real stamp.
        return cls(
            version=data.get("version", 1),
            generated_at=data.get("generated_at") or None,
            rules_evaluated=data.get("rules_evaluated", 0),
            violations=[ConformanceViolation.from_dict(v) for v in data.get("violations", [])],
            cycles=cycles,
            total_cycles=data.get("total_cycles", len(cycles)),
            total_capped=bool(data.get("total_capped", False)),
            evidence=data.get("evidence"),
            matchers=None
            if data.get("empty_matchers") is None
            else {
                **{k: data.get(k) for k in MATCHER_KEYS},
                **({"pattern_changes": data["pattern_changes"]} if "pattern_changes" in data else {}),
            },
        )


# ---------------------------------------------------------------------------
# Checking (pure)
# ---------------------------------------------------------------------------


@dataclass
class _CompiledRule:
    """A rule with its source/target matchers precompiled."""

    rule: ConformanceRule
    source_pred: MatcherPredicate
    target_pred: MatcherPredicate

    def matches(self, src: SystemNode, tgt: SystemNode, tags_by_repo: dict[str, list[str]]) -> bool:
        return self.source_pred(src, tags_by_repo) and self.target_pred(tgt, tags_by_repo)


def _compile(
    rule: ConformanceRule, nodes: Collection[SystemNode], tags_by_repo: dict[str, list[str]]
) -> _CompiledRule:
    return _CompiledRule(
        rule=rule,
        source_pred=_covering(rule.source, nodes, tags_by_repo, allow=rule.allow)[0],
        target_pred=_covering(rule.target, nodes, tags_by_repo, allow=rule.allow)[0],
    )


def _covering(
    raw: str,
    nodes: Collection[SystemNode],
    tags_by_repo: dict[str, list[str]],
    *,
    allow: bool = False,
) -> tuple[MatcherPredicate, Renaming | None]:
    """What *raw* covers among *nodes*, and what it was written for when names have changed.

    A name that has moved to another service keeps its earlier meaning when a
    stored graph recorded it (:attr:`SystemNode.former`). With no record it could be
    either service, which is read strictly (:meth:`Renaming.strict`).
    """
    covers = compile_matcher(raw)
    pattern = raw.strip()

    def had_it(node: SystemNode) -> bool:
        return any(fnmatchcase(name, pattern) for name in _earlier_names(node))

    now = [n for n in nodes if covers(n, tags_by_repo)]
    was = [n for n in nodes if n.service_path and not covers(n, tags_by_repo) and had_it(n)]
    if not was:
        return covers, None
    # Of those covered now, the ones that only took the name.
    took = [n for n in now if not (_covers_place(n, pattern) or had_it(n))]
    renaming = _renaming(pattern, was, now, took)
    if now and not any(n.former for n in was):
        renaming = renaming.strict(exempts=allow)
    ids = {n.id for n in now}
    if renaming.covers != "both":
        ids -= {n.id for n in took}
    if renaming.covers in ("both", "earlier"):
        ids |= {n.id for n in was}
    return (lambda node, _tags: node.id in ids), renaming


def _renaming(
    pattern: str, was: list[SystemNode], now: list[SystemNode], took: list[SystemNode]
) -> Renaming:
    certain = [n for n in now if n not in took]
    always = [pattern] if any(n.repo == pattern for n in certain) else [n.id for n in certain]
    return Renaming(
        tuple((n.name, n.service_path or "") for n in was),
        tuple(n.id for n in took),
        always=tuple(always),
    )


def _covers_place(node: SystemNode, pattern: str) -> bool:
    return fnmatchcase(node.id, pattern) or fnmatchcase(node.repo, pattern)


def _earlier_names(node: SystemNode) -> tuple[str, ...]:
    """What *node* was called before; its folder (the name up to 0.65) when that is not known."""
    if not node.service_path:
        return (node.name,)
    if node.former is None:
        return (posixpath.basename(node.service_path),)
    return tuple(node.former) or (node.name,)


def _known_nodes(graph: SystemGraph, tags_by_repo: dict[str, list[str]]) -> list[SystemNode]:
    """Every service a rule may name: a repo no link was found for has no node, but it exists."""
    alone = sorted(set(tags_by_repo) - {n.repo for n in graph.nodes})
    repos = [SystemNode(id=r, repo=r, service_path=None, name=r) for r in alone]
    return [*graph.known_nodes, *repos]


def check_conformance(
    graph: SystemGraph,
    rules: list[ConformanceRule],
    tags_by_repo: dict[str, list[str]] | None = None,
) -> list[ConformanceViolation]:
    """Return the structural dependencies that violate the deny rules.

    For every structural edge ``source -> target``, a deny rule whose matchers
    cover both ends raises a violation, unless an ``allow`` rule also covers the
    edge (an explicit exception). Pure and O(edges x rules); the graph is
    service-granular so that stays small.
    """
    tags_by_repo = tags_by_repo or {}
    nodes = _known_nodes(graph, tags_by_repo)
    deny = [_compile(r, nodes, tags_by_repo) for r in rules if not r.allow]
    allow = [_compile(r, nodes, tags_by_repo) for r in rules if r.allow]
    if not deny:
        return []

    nodes_by_id = {n.id: n for n in graph.nodes}
    violations: list[ConformanceViolation] = []

    for edge in graph.edges:
        if not edge.structural:
            continue
        src = nodes_by_id.get(edge.source)
        tgt = nodes_by_id.get(edge.target)
        if src is None or tgt is None:
            continue
        for compiled in deny:
            if not compiled.matches(src, tgt, tags_by_repo):
                continue
            # A matching allow rule whitelists this specific edge.
            if any(a.matches(src, tgt, tags_by_repo) for a in allow):
                break
            violations.append(
                ConformanceViolation(
                    rule_source=compiled.rule.source,
                    rule_target=compiled.rule.target,
                    rule_description=compiled.rule.description,
                    source=src.id,
                    source_name=src.name,
                    target=tgt.id,
                    target_name=tgt.name,
                    edge_id=edge.id,
                    edge_kind=edge.kind,
                )
            )
            break  # one violation per edge — the first deny rule that fires

    violations.sort(key=lambda v: (v.source, v.target, v.edge_kind))
    return violations


def rule_matchers(
    graph: SystemGraph,
    rules: list[ConformanceRule],
    tags_by_repo: dict[str, list[str]] | None = None,
) -> MatcherCheck:
    """The matchers of *rules* that cover no service of *graph*. None is named while a repo
    of the workspace is unread: the service could be in it."""
    tags_by_repo = tags_by_repo or {}
    nodes = _known_nodes(graph, tags_by_repo)
    names = {text for n in nodes for text in (n.id, n.repo, n.name)}
    tags = {f"tag:{tag}" for n in nodes for tag in tags_by_repo.get(n.repo, ())}

    def matcher(rule: ConformanceRule, side: str) -> Matcher[SystemNode]:
        text = getattr(rule, side).strip()
        covers, renaming = _covering(
            getattr(rule, side), nodes, tags_by_repo, allow=rule.allow
        )
        return Matcher(
            f"Rule {rule.source} {'->' if rule.allow else '!->'} {rule.target}",
            text,
            lambda node: covers(node, tags_by_repo),
            tags if text.startswith("tag:") else names,
            renaming,
        )

    matchers = [matcher(rule, side) for rule in rules for side in ("source", "target")]
    unread = sorted(set(tags_by_repo) - {n.repo for n in graph.nodes} - set(graph.repo_provenance))
    missing = f"the last workspace update did not read {', '.join(unread)}" if unread else None
    return check_matchers(matchers, nodes, noun="service in the system graph", missing=missing)


def pattern_changes(
    last: SystemGraph,
    graph: SystemGraph,
    rules: list[ConformanceRule],
    tags_by_repo: dict[str, list[str]] | None = None,
) -> list[str]:
    """The services each pattern of *rules* covers now and did not in *last*, because
    their names changed in between. It drops none: see :func:`_covering`.

    Only the update that changes the names can tell. After it, an old pattern
    reads the same as one written with the new names.
    """
    tags = tags_by_repo or {}
    before = {n.id: n for n in last.known_nodes}
    nodes = _known_nodes(graph, tags)
    renamed = [n for n in nodes if n.id in before and before[n.id].name != n.name]
    out: list[str] = []
    ends = [(m.strip(), rule.allow) for rule in rules for m in (rule.source, rule.target)]
    for text, allow in dict.fromkeys(ends):
        if not renamed or not is_pattern(text):
            continue
        covered = _covering(text, list(before.values()), tags, allow=allow)[0]
        covers = _covering(text, nodes, tags, allow=allow)[0]
        came = [
            f"{n.id} ('{before[n.id].name}' to '{n.name}')"
            for n in renamed
            if covers(n, tags) and not covered(before[n.id], tags)
        ]
        if came:
            out.append(
                f"The pattern '{text}' in a rule now also covers {listed(came)}, as service "
                "names changed. Write an id to name one service."
            )
    return list(dict.fromkeys(out))


def build_conformance_report(
    graph: SystemGraph,
    rules: list[ConformanceRule],
    tags_by_repo: dict[str, list[str]] | None = None,
    *,
    generated_at: str | None = None,
) -> ConformanceReport:
    """Assemble the full governance report: rule violations + dependency cycles.

    Building a report *is* running the check, so ``generated_at`` defaults to
    now rather than to empty. Only a report nobody built is unstamped.
    """
    violations = check_conformance(graph, rules, tags_by_repo)
    cycles, total_cycles, total_capped = detect_cycles(graph)
    return ConformanceReport(
        generated_at=generated_at or datetime.now(UTC).isoformat(),
        rules_evaluated=len(rules),
        violations=violations,
        cycles=cycles,
        total_cycles=total_cycles,
        total_capped=total_capped,
        evidence=graph_evidence(graph).to_dict(),
        matchers=rule_matchers(graph, rules, tags_by_repo).to_dict(),
    )


def tags_by_repo_from_config(ws_config: WorkspaceConfig) -> dict[str, list[str]]:
    """Build the repo-alias → tags map service nodes inherit for matching."""
    return {entry.alias: list(entry.tags) for entry in ws_config.repos}


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def save_conformance_report(report: ConformanceReport, workspace_root: Path) -> Path:
    """Write the report to ``.repowise-workspace/conformance.json``."""
    data_dir = ensure_workspace_data_dir(workspace_root)
    out_path = data_dir / CONFORMANCE_FILENAME
    # Atomic: the MCP enricher reads these artifacts from a separate
    # process and must never observe a half-written file.
    atomic_write_text(
        out_path, json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
    )
    return out_path


def load_conformance_report(workspace_root: Path) -> ConformanceReport | None:
    """Load the report, or ``None`` if missing/unparseable."""
    path = workspace_root / WORKSPACE_DATA_DIR / CONFORMANCE_FILENAME
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return ConformanceReport.from_dict(data)
    except Exception:
        _log.warning("Failed to load conformance report from %s", path, exc_info=True)
        return None


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


def run_conformance_check(
    ws_config: WorkspaceConfig,
    workspace_root: Path,
    graph: SystemGraph,
    *,
    generated_at: str | None = None,
    last: SystemGraph | None = None,
) -> ConformanceReport:
    """Build and persist the conformance report from the latest system graph.

    *last* is the graph before it, for :func:`pattern_changes`.

    Called from ``run_cross_repo_hooks`` after the system graph is built. Cycle
    detection runs even with no rules declared, so a workspace gets the cycle
    half of governance for free.
    """
    report = build_conformance_report(
        graph,
        ws_config.conformance.rules,
        tags_by_repo_from_config(ws_config),
        generated_at=generated_at,
    )
    tags = tags_by_repo_from_config(ws_config)
    if last and (changes := pattern_changes(last, graph, ws_config.conformance.rules, tags)):
        report.matchers = {**(report.matchers or {}), "pattern_changes": changes}
    out_path = save_conformance_report(report, workspace_root)
    _log.info(
        "Conformance check complete: %d violation(s), %d cycle(s) from %d rule(s) → %s",
        len(report.violations),
        len(report.cycles),
        report.rules_evaluated,
        out_path,
    )
    return report
