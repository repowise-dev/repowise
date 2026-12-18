"""Remediation units: one unit of sized work per stored finding, read, never recomputed.

:func:`collect_units` runs one source per theme over what the index stores
(the Fix-first queue, refactoring plans, dead-code findings, security
findings and dismissals, imported advisories with their tiers, health
findings on test gaps, component ownership) and turns each candidate into a
:class:`~.model.Unit`. Every source keeps production code only, by the
stored ``code_origin`` (``path_origin()`` for a file with no health row).
Secrets are the one exception: a provider key leaks wherever it sits.

A candidate is sized when ``finding_precision.yaml`` clears its ``(layer, kind,
language family)`` (:mod:`.finding_precision`). Everything else is counted in
``observations`` under ``"<theme>:<kind>:<reason>"``, and listed there with
``include_observations``. A plan is attached only when its plan type is
cleared for the language, so a unit on a preview language stays finding-led.

A unit id is ``model.unit_id`` over the identity the source layer keeps across
runs. Its status is read from the repo report's mark stores
(:mod:`repowise.core.report.first_look.marks`): a unit names the stored rows
it stands for as members, so ``repowise mark <unit id> false-positive``
writes to the same rows a repo report item would, and an answer given in
either surface shows in both. A unit no store holds (a secret, an upgrade, a
component) keeps its answer under its own id.
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, cast

from sqlalchemy import select

from repowise.core.analysis.health.effort import effort_bucket
from repowise.core.ingestion.git_indexer._constants import PRIOR_DEFECT_WINDOW_LABEL
from repowise.core.report.first_look.model import (
    Item,
    Link,
    Location,
    Member,
    PromptRef,
    dead_code_ref,
)
from repowise.core.report.model import ReportContext

from .finding_precision import FindingPrecision
from .model import Observations, Unit, unit_id

logger = logging.getLogger(__name__)

#: Refactoring plans sold under ``structure``; every other plan type rides on
#: a ``complexity`` unit.
STRUCTURE_TYPES = frozenset({"split_file", "extract_class", "break_cycle"})
#: A derived (not declared) component this large gets a ``knowledge`` unit (D7).
KNOWLEDGE_MIN_FILES = 20
#: The test-gap markers the ``tests`` theme reads.
TEST_GAP_MARKERS = ("untested_hotspot", "untested_complexity")
#: Basis paths a function counts for, at most (CCN capped, as the sizer caps it).
MAX_BASIS_PATHS = 20

#: Size drivers counted in lines; their bucket is ``effort_bucket``.
_LINE_DRIVERS = frozenset({"lines_touched", "lines_removed", "nloc"})
#: Ceilings of S, M and L for drivers that are counts, not lines. Ceiling:
#: fixed ladders until a sizer profile owns them; the bucket is a label, the
#: hours come from a sizer plugin.
_LADDERS: dict[str, tuple[int, int, int]] = {
    "secrets": (1, 3, 10),
    "sites": (1, 3, 10),
    "semver_distance": (1, 2, 3),
    "basis_paths": (5, 20, 40),
    "component_nloc": (5_000, 20_000, 50_000),
}
#: Person-triaged rows stay units, so their mark reads back as the unit's status.
_UNRESOLVED = ("open", "acknowledged", "false_positive")
_SEMVER = {"patch": 1, "minor": 2, "major": 3, "unknown": 2}
#: A mark's item status as a unit status.
_STATUS = {
    "open": "open",
    "done": "done",
    "resolved": "done",
    "acknowledged": "ack",
    "false_positive": "false_positive",
    "snoozed": "snoozed",
}


def language_of(path: str) -> str | None:
    """The language id of *path*, read off its extension; ``None`` when unknown."""
    from repowise.core.ingestion.models import EXTENSION_TO_LANGUAGE

    return EXTENSION_TO_LANGUAGE.get(PurePosixPath(path).suffix.lower())


def size(driver: str, value: int) -> dict[str, Any]:
    """``{driver, value, bucket}``: lines through ``effort_bucket``, counts on their ladder."""
    value = max(int(value or 0), 0)
    if driver in _LINE_DRIVERS or driver not in _LADDERS:
        return {"driver": driver, "value": value, "bucket": effort_bucket(value)}
    ceilings = _LADDERS[driver]
    bucket = next((b for c, b in zip(ceilings, "SML", strict=True) if value <= c), "XL")
    return {"driver": driver, "value": value, "bucket": bucket}


def size_ladders() -> dict[str, dict[str, int]]:
    """The S, M and L ceilings of every size driver: ``lines`` and each count ladder."""
    from repowise.core.analysis.health.effort import _CEILINGS, EFFORT_ORDER

    ladders = {"lines": {label: ceiling for ceiling, label in _CEILINGS}}
    for driver, ceilings in _LADDERS.items():
        ladders[driver] = dict(zip(EFFORT_ORDER, ceilings, strict=False))
    return ladders


def _span(start: int | None, end: int | None) -> int:
    return end - start + 1 if start and end and end >= start else 0


def _details(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        out = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


# ---------------------------------------------------------------------------
# The collector every source writes to
# ---------------------------------------------------------------------------


@dataclass
class _Collector:
    report: ReportContext
    finding_precision: FindingPrecision
    repo: str
    #: :class:`~repowise.core.report.first_look.context.FirstLookContext`: origins,
    #: health metrics and per-file facts, the rows ``repowise next`` reads.
    files: Any
    include: bool
    paths: dict[str, str] = field(default_factory=dict)
    #: Files with high recent churn, and each file's bug-fix commits in the
    #: defect window (about six months): the rows the portfolio counts.
    hotspots: set[str] = field(default_factory=set)
    fixes: dict[str, int] = field(default_factory=dict)
    #: Each sold unit (a :class:`~.model.Unit`) with the stored rows it stands for.
    units: list[tuple[dict[str, Any], tuple[Member, ...]]] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    items: list[dict[str, Any]] = field(default_factory=list)
    _lines: dict[str, list[str] | None] = field(default_factory=dict)
    #: Unit id to the fingerprint an answer under that id holds against.
    answers: dict[str, str] = field(default_factory=dict)

    def lines(self, path: str) -> list[str] | None:
        """*path*'s lines in the checkout, read once; ``None`` when it cannot be read."""
        if path not in self._lines:
            try:
                text = (Path(self.report.repo_root) / path).read_text(
                    encoding="utf-8", errors="replace"
                )
                self._lines[path] = text.splitlines()
            except OSError:
                self._lines[path] = None
        return self._lines[path]

    def component(self, path: str | None) -> str | None:
        return self.paths.get(path) if path else None

    def production(self, path: str) -> bool:
        return self.files.is_production(path)

    def observe(self, theme: str, kind: str, reason: str, **item: Any) -> None:
        key = f"{theme}:{kind}:{reason}"
        self.counts[key] = self.counts.get(key, 0) + 1
        if self.include:
            self.items.append({"theme": theme, "kind": kind, "reason": reason, **item})

    def sells(
        self,
        theme: str,
        layer: str,
        kind: str,
        language: str | None,
        *,
        ecosystem: str | None = None,
        **item: Any,
    ) -> bool:
        """Whether ``finding_precision.yaml`` clears *kind*; an observation when it does not.

        An advisory has no language: it is judged on its package *ecosystem*.
        """
        verdict, reason = self.finding_precision.verdict(layer, kind, ecosystem or language)
        if verdict == "sized":
            return True
        self.observe(theme, kind, reason, layer=layer, language=language, **item)
        return False

    def facts(self, path: str, **extra: Any) -> dict[str, Any]:
        """The measured inputs of *path* the index holds, plus *extra*."""
        out: dict[str, Any] = {"language": language_of(path), "origin": self.files.origin(path)}
        metric = self.files.metric(path)
        if metric is not None:
            out["nloc"] = int(metric.nloc or 0)
            if metric.score is not None:
                extra.setdefault("file_health", float(metric.score))
            if metric.max_ccn is not None:
                out["ccn"] = int(metric.max_ccn)
            if metric.line_coverage_pct is not None:
                out["coverage"] = {"pct": float(metric.line_coverage_pct), "basis": "measured"}
        found = self.files.facts.files.get(path)
        if found is not None:
            out["churn_90d"] = found.commits_90d
            for key, value in (
                ("dependents", found.dependents),
                ("bus_factor", found.bus_factor),
                ("reaching_tests", found.tests_reaching),
            ):
                if value is not None:
                    out[key] = value
            extra.setdefault("fix_commits_90d", found.fix_commits_90d)
        if path in self.hotspots:
            out["hotspot"] = True
        if path in self.fixes:
            out["fix_count_6m"] = self.fixes[path]
        out["extra"] = extra
        return out

    def risk(self, path: str) -> list[str]:
        """Evidence lines for leaving *path* as it is; never a money figure."""
        lines: list[str] = []
        metric = self.files.metric(path)
        if metric is not None and metric.score is not None and float(metric.score) < 4.0:
            lines.append(f"file health {float(metric.score):.1f} of 10, in the at-risk band")
        # Bug fixes are counted over the defect window, as ``fix_count_6m`` and the
        # package's lead note count them, so one package never mixes two windows for one fact.
        if self.fixes.get(path):
            n = self.fixes[path]
            lines.append(
                f"{n} bug-fix commit{'' if n == 1 else 's'} in {PRIOR_DEFECT_WINDOW_LABEL}"
            )
        found = self.files.facts.files.get(path)
        if found is not None:
            if found.commits_90d:
                n = found.commits_90d
                lines.append(f"{n} commit{'' if n == 1 else 's'} in 90 days")
            if found.dependents:
                lines.append(f"{found.dependents} file(s) depend on it")
        return lines

    def tests(self, path: str) -> dict[str, Any]:
        metric = self.files.metric(path)
        if metric is not None and metric.line_coverage_pct is not None:
            pct = float(metric.line_coverage_pct)
            return {
                "reaching": [],
                "basis": "measured",
                "missing": pct == 0.0,
                "nearest_test_file": None,
            }
        found = self.files.facts.files.get(path)
        reaching = found.tests_reaching if found is not None else None
        if reaching is None:
            return {"reaching": [], "basis": "unknown", "missing": False, "nearest_test_file": None}
        return {
            "reaching": [],
            "basis": "graph",
            "missing": reaching == 0,
            "nearest_test_file": None,
        }

    def add(self, members: Iterable[Member] = (), **fields: Any) -> None:
        """One sold unit; ``fields`` are the :class:`~.model.Unit` keys, plus
        ``path`` (where its facts are read) and ``answer_fingerprint`` (what an
        answer kept under the unit id holds against)."""
        path = fields.pop("path", None)
        answer = fields.pop("answer_fingerprint", "")
        unit: dict[str, Any] = {
            "id": unit_id(self.repo, fields["theme"], fields["kind"], fields["identity"]),
            "repo": self.repo,
            "component": self.component(path),
            "effort": None,
            "plan": None,
            "first_step": None,
            "safe_to_delete": False,
            "status": "open",
            "risk_if_not_done": self.risk(path) if path else [],
            "tests": self.tests(path)
            if path
            else {"reaching": [], "basis": "unknown", "missing": False, "nearest_test_file": None},
            **fields,
        }
        self.units.append((unit, tuple(members)))
        self.answers[unit["id"]] = answer


def _plan(plan_id: str, kind: str, steps: int, judgment: bool) -> dict[str, Any]:
    return {
        "plan_id": plan_id,
        "type": kind,
        "applicability": "judgment" if judgment or kind == "break_cycle" else "mechanical",
        "steps": int(steps or 0),
        "command": f"repowise health --plan {plan_id}",
    }


def _location(
    path: str, symbol: str | None = None, start: int | None = None, end: int | None = None
) -> dict[str, Any]:
    return {"path": path, "symbol": symbol, "line_start": start, "line_end": end}


# ---------------------------------------------------------------------------
# security
# ---------------------------------------------------------------------------


async def _security_rows(c: _Collector) -> tuple[list[dict[str, Any]], set[tuple[str, str]]]:
    """Working-tree rows (high and med) no dismissal silences, and the
    ``(path, kind)`` pairs also found in git history."""
    from repowise.core.analysis.security.dismissals import apply_dismissals, read_dismissals
    from repowise.core.persistence.models import SecurityFinding as S

    found = await c.report.session.execute(
        select(S.file_path, S.kind, S.severity, S.snippet, S.line_number, S.commit_sha).where(
            S.repository_id == c.report.repository_id, S.severity.in_(("high", "med"))
        )
    )
    rows, history = [], set()
    for path, kind, severity, snippet, line, sha in found.all():
        if sha:
            history.add((path, kind))
            continue
        rows.append(
            {
                "file_path": path,
                "kind": kind,
                "severity": severity,
                "snippet": snippet or "",
                "line": line,
                "fingerprint": _secret_fingerprint(c, path, kind, snippet or "", line),
            }
        )
    dismissals = read_dismissals(c.report.repo_root)
    kept = apply_dismissals(rows, dismissals).kept if dismissals else rows
    return kept, history


def _secret_fingerprint(c: _Collector, path: str, kind: str, snippet: str, line: int | None) -> str:
    """The fingerprint a dismissal records (``row_fingerprint``): a provider key's
    takes the matched line from the checkout as material, so two keys behind
    the same masked prefix stay apart. Without the file or a line, the masked
    snippet alone, which a path-scoped dismissal still matches."""
    from repowise.core.analysis.security.fingerprint import (
        KEY_SHAPE_KINDS,
        fingerprint_of,
        row_fingerprint,
    )

    # Only a key shape's line is material, so no other kind opens the file.
    lines = c.lines(path) if kind in KEY_SHAPE_KINDS else None
    if lines is None or not line:
        return fingerprint_of(path, kind, snippet)
    return row_fingerprint(path, {"kind": kind, "snippet": snippet, "line": line}, lines)


def _secret(c: _Collector, path: str, kind: str, found: list[dict], in_history: bool) -> None:
    from repowise.core.analysis.actions.model import fingerprint
    from repowise.core.analysis.actions.rules.hygiene import _looks_like_code
    from repowise.core.analysis.security.paths import is_provider_key

    # A provider's key format is a credential even in a comment or a README;
    # a keyword match there is a sentence about passwords.
    provider = is_provider_key(kind)
    found = [
        r
        for r in found
        if r["severity"] == "high" and (provider or _looks_like_code(path, r["snippet"]))
    ]
    language = language_of(path)
    if not found or not c.sells("security", "security", kind, language, path=path):
        return
    secrets = len({r["fingerprint"] for r in found})
    c.add(
        theme="security",
        kind=kind,
        rule=kind,
        layer="security",
        identity=f"{path}:{kind}",
        title=f"Rotate and remove the {kind.replace('_', ' ')} in {path}",
        path=path,
        locations=[_location(path, None, r["line"], r["line"]) for r in found],
        facts=c.facts(path, secrets=secrets, in_history=in_history),
        basis="inferred",
        confidence="high",
        size=size("secrets", secrets),
        first_step="Rotate the credential with its provider, then move it out of the file.",
        # A new credential in the same file reopens an answer given to the old one.
        answer_fingerprint=fingerprint(*sorted({r["fingerprint"] for r in found})),
    )
    c.units[-1][0]["risk_if_not_done"].insert(
        0, "a credential in the working tree" + (" and in git history" if in_history else "")
    )


def _code_kind(c: _Collector, path: str, kind: str, found: list[dict]) -> None:
    language = language_of(path)
    if not c.production(path) or not c.sells("security", "security", kind, language, path=path):
        return
    c.add(
        theme="security",
        kind=kind,
        rule=kind,
        layer="security",
        identity=f"{path}:{kind}",
        title=f"Fix {kind.replace('_', ' ')} in {path}",
        path=path,
        locations=[_location(path, None, r["line"], r["line"]) for r in found],
        facts=c.facts(path, sites=len(found)),
        basis="inferred",
        confidence="high" if any(r["severity"] == "high" for r in found) else "medium",
        size=size("sites", len(found)),
    )


async def _security(c: _Collector) -> None:
    from repowise.core.analysis.actions.rules.hygiene import PUBLIC_ENV_KIND
    from repowise.core.analysis.security.patterns import SECRET_KINDS, SYMBOL_NAME_KINDS

    rows, history = await _security_rows(c)
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        if r["kind"] not in SYMBOL_NAME_KINDS:
            grouped[(r["file_path"], r["kind"])].append(r)
    for (path, kind), found in sorted(grouped.items()):
        found.sort(key=lambda r: r["line"] or 0)
        if kind in SECRET_KINDS or kind == PUBLIC_ENV_KIND:
            _secret(c, path, kind, found, (path, kind) in history)
        else:
            _code_kind(c, path, kind, found)


# ---------------------------------------------------------------------------
# dependencies
# ---------------------------------------------------------------------------


def _numbers(version: str | None) -> list[int]:
    out = []
    for part in (version or "").lstrip("vV").split("."):
        digits = part[: len(part) - len(part.lstrip("0123456789"))]
        if not digits:
            break
        out.append(int(digits))
    return out


def semver_distance(version: str | None, target: str) -> str:
    """``major``, ``minor`` or ``patch`` from *version* to *target*; ``unknown`` unparsed."""
    have, want = _numbers(version), _numbers(target)
    if not have or not want:
        return "unknown"
    have, want = [*have, 0, 0][:3], [*want, 0, 0][:3]
    if have[0] != want[0]:
        return "major"
    return "minor" if have[1] != want[1] else "patch"


def _clears(ecosystem: str | None, candidate: str, advisory: Any, key: Any) -> bool:
    """Whether *candidate* is out of *advisory*'s affected ranges; where the
    ranges cannot say, whether it is at or above the advisory's own fix."""
    affected = advisory.advisory.affects(ecosystem, candidate)
    if affected is not None:
        return not affected
    return key(ecosystem, candidate) >= key(ecosystem, advisory.fix)


def _target(ecosystem: str | None, advisories: list[Any]) -> str | None:
    """The lowest fixed version that no advisory still affects, or ``None``."""
    from repowise.core.inventory.versions import version_key

    fixes = sorted({a.fix for a in advisories})
    keyed = [(k, f) for f in fixes if (k := version_key(ecosystem, f)) is not None]
    if len(keyed) != len(fixes):
        return fixes[0] if len(fixes) == 1 else None
    return next(
        (
            f
            for _, f in sorted(keyed)
            if all(_clears(ecosystem, f, a, version_key) for a in advisories)
        ),
        None,
    )


def _upgrade_target(
    c: _Collector, ecosystem: str | None, package: str, advisories: list[Any]
) -> tuple[str, list[Any], list[str]] | None:
    """``(target, advisories it fixes, evidence sites)``, or ``None`` with the
    reason observed. An advisory with no fixed version is never claimed fixed."""
    sold = [a for a in advisories if a.fix]
    for a in advisories:
        if not a.fix:
            c.observe(
                "dependencies",
                "upgrade",
                "no_fixed_version",
                package=package,
                advisory=a.advisory.id,
            )
    target = _target(ecosystem, sold) if sold else None
    if sold and target is None:  # no one fixed version clears them all
        c.observe("dependencies", "upgrade", "no_single_target", package=package)
    if target is None:
        return None
    sites = sorted({s for a in sold for s in a.sites()})
    if sites and not any(c.production(s.split(":", 1)[0]) for s in sites):
        c.observe("dependencies", "upgrade", "non_production_use", package=package)
        return None
    return target, sold, sites


def _upgrade(c: _Collector, ecosystem: str | None, package: str, advisories: list[Any]) -> None:
    """One unit for the upgrade that fixes every sold advisory it folds."""
    found = _upgrade_target(c, ecosystem, package, advisories)
    if found is None:
        return
    target, sold, sites = found
    paths = [s.split(":", 1)[0] for s in sites]
    version = next((a.version for a in sold if a.version), None)
    distance = semver_distance(version, target)
    tier = "package_called" if any(a.called for a in sold) else "imported"
    c.add(
        theme="dependencies",
        kind="upgrade",
        rule=tier,
        layer="advisories",
        identity=f"{ecosystem or ''}:{package}@{target}",
        title=f"Upgrade {package} {version or ''} to {target}".replace("  ", " "),
        locations=[_location(p) for p in dict.fromkeys(paths)],
        facts={
            "language": None,
            "origin": "production",
            "extra": {
                "package": package,
                "ecosystem": ecosystem,
                "version": version,
                "target": target,
                "advisories": sorted({a.advisory.id for a in sold}),
                "semver_distance": distance,
                "call_sites": len(sites),
                "tier": tier,
            },
        },
        basis="measured" if tier == "package_called" else "inferred",
        confidence="high",
        size=size("semver_distance", _SEMVER[distance]),
        first_step=f"Raise {package} to {target} and run the tests that reach its call sites.",
    )
    unit = c.units[-1][0]
    unit["component"] = c.component(paths[0] if paths else None)
    unit["risk_if_not_done"] = [
        f"{len(sold)} advisory(ies) on {package}, tier {tier}",
        *([f"{len(sites)} place(s) in production code import or call it"] if sites else []),
    ]


async def _dependencies(c: _Collector) -> None:
    from repowise.core.inventory.advisory_tiers import tier_advisories

    tiered = await tier_advisories(c.report.session, c.report.repository_id, c.report.repo_root)
    grouped: dict[tuple[str | None, str], list[Any]] = defaultdict(list)
    for a in tiered or ():
        grouped[(a.ecosystem, a.package)].append(a)
    for (ecosystem, package), advisories in sorted(
        grouped.items(), key=lambda p: (p[0][0] or "", p[0][1])
    ):
        sold = [
            a
            for a in advisories
            if c.sells(
                "dependencies",
                "advisories",
                a.shown_tier,
                None,
                ecosystem=ecosystem,
                package=package,
                advisory=a.advisory.id,
            )
        ]
        if sold:
            _upgrade(c, ecosystem, package, sold)


# ---------------------------------------------------------------------------
# complexity and performance (the Fix-first queue), structure (plans)
# ---------------------------------------------------------------------------


@dataclass
class _Plans:
    """The stored rows Fix-first items name, read once."""

    findings: dict[str, Any] = field(default_factory=dict)
    opportunities: dict[str, Any] = field(default_factory=dict)
    plans: dict[str, Any] = field(default_factory=dict)
    perf: dict[str, Any] = field(default_factory=dict)


async def _rows_by(session: Any, model: Any, key: Any, where: Any, ids: set[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    ids_sorted = sorted(i for i in ids if i)
    for n in range(0, len(ids_sorted), 500):
        found = await session.execute(select(model).where(where, key.in_(ids_sorted[n : n + 500])))
        out.update({getattr(r, key.key): r for r in found.scalars()})
    return out


async def _read_plans(c: _Collector, items: list[Any]) -> _Plans:
    from repowise.core.persistence.models import HealthFinding as H
    from repowise.core.persistence.models import PerformanceOpportunity as P
    from repowise.core.persistence.models import RefactoringOpportunity as O
    from repowise.core.persistence.models import RefactoringSuggestion as S

    rid, session = c.report.repository_id, c.report.session
    finding_ids = {f for i in items for f in i.source.finding_ids}
    opp_ids = {i.source.opportunity_id for i in items if i.kind == "refactor"}
    plan_ids = {p for i in items for p in i.source.plan_ids}
    perf_ids = {i.source.opportunity_id for i in items if i.kind == "perf_fix"}
    return _Plans(
        findings=await _rows_by(session, H, H.public_id, H.repository_id == rid, finding_ids),
        opportunities=await _rows_by(session, O, O.opportunity_id, O.repository_id == rid, opp_ids),
        plans=await _rows_by(session, S, S.public_id, S.repository_id == rid, plan_ids),
        perf=await _rows_by(session, P, P.opportunity_id, P.repository_id == rid, perf_ids),
    )


def _lead(fix: Any, plans: _Plans) -> tuple[str | None, str | None, dict[str, Any] | None]:
    """``(marker, plan type, plan)`` of a Fix-first item; plan ``None`` for a finding."""
    if fix.kind == "finding":
        row = next((plans.findings[f] for f in fix.source.finding_ids if f in plans.findings), None)
        return (row.biomarker_type if row is not None else None), None, None
    return _refactor_lead(fix, plans)


def _refactor_lead(fix: Any, plans: _Plans) -> tuple[str | None, str | None, dict[str, Any] | None]:
    opp = plans.opportunities.get(fix.source.opportunity_id or "")
    if opp is not None:
        # ``health --plan`` opens a plan, so the command names the lead plan.
        lead = _lead_plan_id(opp.details_json)
        plan = _plan(
            lead or opp.opportunity_id,
            opp.lead_refactoring_type,
            opp.step_count,
            bool(opp.judgment_steps),
        )
        return opp.lead_biomarker, opp.lead_refactoring_type, plan
    row = next((plans.plans[p] for p in fix.source.plan_ids if p in plans.plans), None)
    if row is None:
        return None, None, None
    steps = len(_details(row.plan_json).get("steps") or ())
    return (
        row.source_biomarker or None,
        row.refactoring_type,
        _plan(row.public_id or row.id, row.refactoring_type, steps, True),
    )


def _lead_plan_id(details_json: Any) -> str | None:
    """The first member plan id an opportunity's details list."""
    steps = _details(details_json).get("steps") or ()
    return next(
        (str(s["plan_id"]) for s in steps if isinstance(s, dict) and s.get("plan_id")), None
    )


def _fix_members(fix: Any) -> tuple[Member, ...]:
    if fix.kind == "perf_fix":
        ref = fix.source.opportunity_id
        return (Member("performance", ref),) if ref else ()
    if fix.kind == "refactor" and fix.source.opportunity_id:
        return (Member("refactoring_opportunity", fix.source.opportunity_id),)
    if fix.kind == "refactor":
        return tuple(Member("refactoring_plan", p) for p in fix.source.plan_ids)
    return tuple(Member("health_finding", f) for f in fix.source.finding_ids)


#: A planner's extraction step: ``Extract lines 1033-1065 of retrieveLoan into ...``.
_EXTRACT_STEP_RE = re.compile(r"^Extract lines (\d+-\d+) of (\S+?)\b")


def _uncleared_step(fix: Any) -> str | None:
    """The first step of a unit whose extraction plan the precision table does not
    clear: the cut it found is a lead to check, never a named helper to write."""
    text = fix.action.steps[0].text if fix.action.steps else ""
    found = _EXTRACT_STEP_RE.match(text or "")
    if not found:
        return None
    lines, symbol = found.groups()
    return (
        f"Plan the break-up of {symbol} in stages behind tests. A first cut to check: lines {lines}"
    )


def _fix_unit(c: _Collector, fix: Any, theme: str, kind: str, layer: str, **fields: Any) -> None:
    t = fix.target
    # The lines Fix first sized the item from; the target's span where it has none.
    lines = fix.effort.lines or _span(t.line_start, t.line_end)
    path = t.file_path
    first = fields.pop("first_step", None) or (
        fix.action.steps[0].text if fix.action.steps else fix.action.summary or None
    )
    c.add(
        _fix_members(fix),
        theme=theme,
        kind=kind,
        layer=layer,
        title=fix.title,
        path=path,
        locations=[_location(path, t.symbol, t.line_start, t.line_end)],
        confidence=fix.confidence.level,
        size=size("lines_touched", lines),
        first_step=first,
        **fields,
    )
    unit = c.units[-1][0]
    unit["facts"]["lines_touched"] = lines


def _complexity_one(c: _Collector, fix: Any, plans: _Plans) -> None:
    path = fix.target.file_path
    marker, plan_type, plan = _lead(fix, plans)
    if plan_type in STRUCTURE_TYPES:
        return  # the structure source reads the plan itself
    kind = marker or fix.kind
    language = language_of(path)
    if fix.confidence.level not in ("high", "medium"):
        c.observe("complexity", kind, "low_confidence", path=path)
        return
    if not c.sells("complexity", "health", kind, language, path=path, symbol=fix.target.symbol):
        return
    if plan is not None:
        verdict, reason = c.finding_precision.verdict("refactoring", plan_type or "", language)
        if verdict != "sized":
            c.observe("complexity", f"plan:{plan_type}", reason, path=path)
            plan = None
    identity = (
        f"{plan_type}:{path}::{fix.target.symbol or ''}"
        if fix.kind == "refactor"
        else next(iter(fix.source.finding_ids), fix.id)
    )
    _fix_unit(
        c,
        fix,
        "complexity",
        kind,
        "health",
        first_step=_uncleared_step(fix) if plan is None else None,
        rule=f"fix_first:{fix.kind}",
        identity=identity,
        facts=c.facts(path, fix_first_id=fix.id, tier=fix.tier),
        basis="measured",
        plan=plan,
    )


def _perf_row(row: Any) -> tuple[str, bool, int]:
    """A performance cause's ``(marker, profiled, call sites)``."""
    from repowise.core.analysis.health.worth import measured, perf_facets

    if row is None:
        return "perf_fix", False, 0
    return (
        row.biomarker_type,
        measured(perf_facets(row)),
        int(row.affected_call_sites_total or 0),
    )


def _performance_one(c: _Collector, fix: Any, plans: _Plans) -> None:
    path = fix.target.file_path
    marker, runtime, sites = _perf_row(plans.perf.get(fix.source.opportunity_id or ""))
    if fix.tier == "investigate" or not fix.action.steps:
        c.observe("performance", marker, "no_next_step", path=path)
        return
    gate = "measured_hotspot" if runtime else marker
    if not c.sells("performance", "performance", gate, language_of(path), path=path):
        return
    _fix_unit(
        c,
        fix,
        "performance",
        marker,
        "performance",
        rule="fix_first:perf_fix",
        identity=fix.source.opportunity_id or fix.id,
        facts=c.facts(path, fix_first_id=fix.id, tier=fix.tier, call_sites=sites),
        basis="measured" if runtime else "inferred",
    )


async def _fix_first(c: _Collector) -> None:
    """``complexity`` and ``performance``: the queue's due items in production code."""
    from repowise.core.analysis.health.queue.order import DUE_TIERS
    from repowise.core.persistence.crud.analysis.fix_first import load_fix_first

    queue = await load_fix_first(c.report.session, c.report.repository_id, limit=None, verify=False)
    items = [
        i
        for i in queue.items
        if (i.tier in DUE_TIERS or (i.kind == "perf_fix" and i.tier == "investigate"))
        and c.production(i.target.file_path)
    ]
    plans = await _read_plans(c, items)
    for fix in items:
        if fix.kind == "perf_fix":
            _performance_one(c, fix, plans)
        else:
            _complexity_one(c, fix, plans)


async def _structure(c: _Collector) -> None:
    """Split File, Extract Class and Break Cycle plans, high confidence, cleared types."""
    from repowise.core.persistence.models import RefactoringSuggestion as S

    # Columns, not entities: a plan's evidence, blast radius and rank JSON are
    # most of its row and none of it reaches a unit.
    rows = (
        await c.report.session.execute(
            select(
                S.id,
                S.public_id,
                S.refactoring_type,
                S.file_path,
                S.target_symbol,
                S.line_start,
                S.line_end,
                S.confidence,
                S.blast_size,
                S.plan_json,
            ).where(
                S.repository_id == c.report.repository_id,
                S.status.in_(_UNRESOLVED),
                S.refactoring_type.in_(sorted(STRUCTURE_TYPES)),
            )
        )
    ).all()
    for row in sorted(rows, key=lambda r: (r.file_path, r.refactoring_type, r.target_symbol)):
        path, kind = row.file_path, row.refactoring_type
        if not c.production(path):
            continue
        if row.confidence != "high":
            c.observe("structure", kind, "plan_confidence", path=path)
            continue
        if not c.sells("structure", "refactoring", kind, language_of(path), path=path):
            continue
        ref = row.public_id or row.id
        lines = _span(row.line_start, row.line_end) or int(
            getattr(c.files.metric(path), "nloc", 0) or 0
        )
        plan = _details(row.plan_json)
        steps = len(plan.get("steps") or plan.get("groups") or ())
        c.add(
            (Member("refactoring_plan", ref),),
            theme="structure",
            kind=kind,
            rule=kind,
            layer="refactoring",
            identity=f"{kind}:{path}::{row.target_symbol}",
            title=f"{kind.replace('_', ' ').capitalize()} in {path}",
            path=path,
            locations=[_location(path, row.target_symbol or None, row.line_start, row.line_end)],
            facts=c.facts(path, lines_touched=lines, blast_size=row.blast_size),
            basis="inferred",
            confidence="high",
            size=size("lines_touched", lines),
            plan=_plan(ref, kind, steps, True),
        )


# ---------------------------------------------------------------------------
# dead code
# ---------------------------------------------------------------------------


def _dead_candidate(c: _Collector, f: Any, excluded: frozenset[str]) -> bool:
    from repowise.core.analysis.dead_code.ran_veto import stored_ran_line
    from repowise.core.analysis.dead_code.serving import TIER_FLOORS
    from repowise.core.analysis.finding_registry import is_served

    return (
        (f.confidence or 0) >= TIER_FLOORS["high"]
        and stored_ran_line(f.evidence_json) is None
        and is_served("dead_code", f.kind, f.file_path, excluded)
        and c.production(f.file_path)
    )


async def _dead_code(c: _Collector) -> None:
    """High-tier ``unused_export`` and ``unreachable_file`` with no runtime contradiction."""
    from repowise.core.analysis.dead_code.serving import is_safe
    from repowise.core.analysis.finding_registry import excluded_types

    excluded = excluded_types()
    for f in await _dead_rows(c):
        if not _dead_candidate(c, f, excluded):
            continue
        path, kind, symbol = f.file_path, f.kind, f.symbol_name
        if not c.sells("dead-code", "dead_code", kind, language_of(path), path=path, symbol=symbol):
            continue
        safe = bool(f.safe_to_delete) and is_safe(f)
        lines = int(f.lines or 0)
        ref = dead_code_ref(kind, symbol, path)
        what = f"{symbol} in {path}" if symbol else path
        c.add(
            (Member("dead_code", ref),),
            theme="dead-code",
            kind=kind,
            rule=kind,
            layer="dead_code",
            identity=ref,
            title=("Delete " if safe else "Verify, then delete ") + what,
            path=path,
            locations=[_location(path, symbol, f.start_line, f.end_line)],
            facts=c.facts(path, lines_removed=lines, confidence=float(f.confidence)),
            basis="inferred",
            confidence="high",
            size=size("lines_removed", lines),
            safe_to_delete=safe,
            first_step=None if safe else "Check for dynamic or reflective use before deleting.",
        )


async def _dead_rows(c: _Collector) -> list[Any]:
    """Open ``unused_export`` and ``unreachable_file`` rows as every surface serves them."""
    from repowise.core.analysis.dead_code.serving import serve_findings
    from repowise.core.persistence.models import DeadCodeFinding as D

    rows = list(
        (
            await c.report.session.execute(
                select(D).where(
                    D.repository_id == c.report.repository_id,
                    D.status.in_(_UNRESOLVED),
                    D.kind.in_(("unused_export", "unreachable_file")),
                )
            )
        ).scalars()
    )
    cut = c.report.cross_repo or {}
    served = serve_findings(rows, cut.get("lookup"), cut.get("alias"))
    return sorted(served, key=lambda f: (f.file_path, f.kind, f.symbol_name or ""))


# ---------------------------------------------------------------------------
# tests
# ---------------------------------------------------------------------------


def _test_gap_layer(marker: str, details: dict[str, Any]) -> str | None:
    """``coverage`` (measured), ``test_reach`` (the graph) or ``None`` (tests reach it)."""
    if marker == "untested_hotspot":
        return "coverage" if details.get("line_coverage_pct") is not None else "test_reach"
    if details.get("coverage_basis") == "measured":
        return "coverage"
    return None if details.get("coverage_tier") == "reached" else "test_reach"


def _test_gap_size(
    c: _Collector, marker: str, details: dict[str, Any], path: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A function's basis paths (CCN, capped) to cover, or a hotspot file's NLOC."""
    if marker == "untested_complexity":
        paths = min(int(details.get("judged_ccn") or details.get("ccn") or 0), MAX_BASIS_PATHS)
        return size("basis_paths", paths), {"basis_paths": paths, "crap": details.get("crap")}
    return size("nloc", int(getattr(c.files.metric(path), "nloc", 0) or 0)), {}


def _test_gap(c: _Collector, row: Any) -> None:
    path, marker = row.file_path, row.biomarker_type
    details = _details(row.details_json)
    layer = _test_gap_layer(marker, details)
    if layer is None:
        c.observe("tests", marker, "reached_by_tests", path=path)
        return
    if details.get("action") == "refactor":  # tests alone cannot bring it under the bar
        c.observe("tests", marker, "calls_for_refactor", path=path)
        return
    if not c.sells("tests", layer, marker, language_of(path), path=path):
        return
    unit_size, extra = _test_gap_size(c, marker, details, path)
    symbol = row.function_name
    c.add(
        (Member("health_finding", row.public_id),) if row.public_id else (),
        theme="tests",
        kind=marker,
        rule=marker,
        layer=layer,
        identity=row.public_id or f"{marker}:{path}::{symbol or ''}",
        title=f"Add tests for {symbol + ' in ' if symbol else ''}{path}",
        path=path,
        locations=[_location(path, symbol, row.line_start, row.line_end)],
        facts=c.facts(path, **extra),
        basis="measured" if layer == "coverage" else "inferred",
        confidence="high" if layer == "coverage" else "medium",
        size=unit_size,
    )


async def _test_gap_rows(c: _Collector, marker: str) -> list[Any]:
    """*marker*'s unresolved findings under the filters ``get_health_findings``
    applies, without its ranking: that reads every open finding on the same
    files as entities, and units are listed by path."""
    from repowise.core.persistence.crud.analysis.health.exclude import (
        _filter_excluded_paths,
        health_exclude_spec,
    )
    from repowise.core.persistence.crud.analysis.shown import shown
    from repowise.core.persistence.models import HealthFinding as H

    session, rid = c.report.session, c.report.repository_id
    found = await session.execute(
        select(
            H.public_id,
            H.biomarker_type,
            H.file_path,
            H.function_name,
            H.line_start,
            H.line_end,
            H.details_json,
        )
        .where(
            H.repository_id == rid,
            H.status.in_(_UNRESOLVED),
            H.biomarker_type == marker,
            shown("health", H.biomarker_type, H.file_path, requested=[marker]),
        )
        .order_by(H.health_impact.desc())
    )
    rows = _filter_excluded_paths(list(found), await health_exclude_spec(session, rid))
    return sorted(rows, key=lambda r: (r.file_path, r.line_start or 0))


async def _tests(c: _Collector) -> None:
    """``untested_hotspot`` and ``untested_complexity`` on production files."""
    for marker in TEST_GAP_MARKERS:
        for row in await _test_gap_rows(c, marker):
            if c.production(row.file_path):
                _test_gap(c, row)


# ---------------------------------------------------------------------------
# knowledge
# ---------------------------------------------------------------------------


def _knowledge_kinds(rolled: dict[str, Any], owners: dict[str, Any]) -> list[str]:
    kinds = []
    bus = rolled.get("bus_factor") or {}
    if bus.get("basis") == "measured" and bus.get("value") == 1:
        kinds.append("bus_factor_1")
    if any(f.get("kind") == "critical_no_active_owner" for f in owners.get("findings") or ()):
        kinds.append("no_active_owner")
    return kinds


async def _knowledge(c: _Collector) -> None:
    """Critical (or large derived) components with bus factor 1 or no active owner."""
    from repowise.core.components.store import component_ownership, component_rollups

    found = await c.report.components()
    chosen = await _active_components(c, _knowledge_components(c, found))
    if not chosen:
        return
    # Bus factor over the production files the unit is sized on, not the tests.
    rollups = await component_rollups(
        c.report.session,
        c.report.repository_id,
        {comp.name: files for comp, files in chosen},
        set(getattr(found, "test_files", ()) or ()),
    )
    bus = {comp.name: (rollups.get(comp.name) or {}).get("bus_factor") for comp, _ in chosen}
    owners, _ = await component_ownership(
        c.report.session, c.report.repository_id, c.report.repo_root, chosen, bus
    )
    for comp, files in chosen:
        kinds = _knowledge_kinds(rollups.get(comp.name) or {}, owners.get(comp.name) or {})
        for kind in kinds:
            if c.sells("knowledge", "ownership", kind, None, component=comp.name):
                active = "no_active_owner" not in kinds
                _knowledge_unit(c, comp, files, kind, bus.get(comp.name) or {}, active)


async def _active_components(
    c: _Collector, chosen: list[tuple[Any, list[str]]]
) -> list[tuple[Any, list[str]]]:
    """The components knowledge work is worth selling for.

    With one active author in 90 days, spreading knowledge has no second person
    to spread it to, so none is (observed, not sized). A derived component no
    one changed in 90 days is dormant: its single owner is a fact, not a risk
    to the work. A component declared critical always stays.
    """
    from repowise.core.components.ownership import CRITICAL_LEVELS
    from repowise.core.components.store import load_activity

    if not chosen:
        return chosen
    activity = await load_activity(
        c.report.session, c.report.repository_id, [p for _, files in chosen for p in files]
    )
    if not activity.available:
        return chosen
    authors = {who for people in activity.recent.values() for who in people}
    kept = []
    for comp, files in chosen:
        critical = comp.criticality in CRITICAL_LEVELS
        if len(authors) <= 1 and not critical:
            c.observe("knowledge", "bus_factor_1", "single_active_author", component=comp.name)
        elif not critical and not any(activity.recent_commits.get(p) for p in files):
            c.observe("knowledge", "bus_factor_1", "dormant_component", component=comp.name)
        else:
            kept.append((comp, files))
    return kept


def _knowledge_components(c: _Collector, found: Any) -> list[tuple[Any, list[str]]]:
    """Components declared critical, or derived with :data:`KNOWLEDGE_MIN_FILES`
    production files, each with its production files."""
    from repowise.core.components.ownership import CRITICAL_LEVELS

    chosen = []
    for comp in found.resolved.components:
        files = [p for p in found.resolved.files.get(comp.name) or () if c.production(p)]
        critical = comp.criticality in CRITICAL_LEVELS
        large = comp.source != "declared" and len(files) >= KNOWLEDGE_MIN_FILES
        if files and (critical or large):
            chosen.append((comp, files))
    return chosen


def _knowledge_unit(
    c: _Collector, comp: Any, files: list[str], kind: str, bus: dict, owner_active: bool
) -> None:
    nloc = sum(int(getattr(c.files.metric(p), "nloc", 0) or 0) for p in files)
    c.add(
        theme="knowledge",
        kind=kind,
        rule=kind,
        layer="ownership",
        identity=comp.name,
        title=f"Spread knowledge of {comp.name}",
        locations=[],
        facts={
            "language": None,
            "origin": "production",
            "nloc": nloc,
            "bus_factor": bus.get("value"),
            "owner_active": owner_active,
            "extra": {"files": len(files), "criticality": comp.criticality},
        },
        basis="inferred",
        confidence="medium",
        size=size("component_nloc", nloc),
        first_step="Pair a second engineer on the next changes and record the design.",
    )
    unit = c.units[-1][0]
    unit["component"] = comp.name
    unit["risk_if_not_done"] = [
        "one person is the primary owner of over half its files"
        if kind == "bus_factor_1"
        else "no declared owner changed it recently",
        *([f"criticality {comp.criticality}"] if comp.criticality else []),
    ]


# ---------------------------------------------------------------------------
# Collecting
# ---------------------------------------------------------------------------

#: One source per theme group, in document order.
SOURCES: tuple[tuple[tuple[str, ...], Callable[[_Collector], Awaitable[None]]], ...] = (
    (("security",), _security),
    (("dependencies",), _dependencies),
    (("complexity", "performance"), _fix_first),
    (("structure",), _structure),
    (("dead-code",), _dead_code),
    (("tests",), _tests),
    (("knowledge",), _knowledge),
)


async def _repo_alias(ctx: ReportContext) -> str:
    if ctx.alias:
        return ctx.alias
    from repowise.core.persistence.models import Repository

    repo = await ctx.session.get(Repository, ctx.repository_id)
    return repo.name if repo is not None else ctx.repo_root.name


async def _component_paths(ctx: ReportContext) -> dict[str, str]:
    found = await ctx.components()
    return {p: name for name, paths in found.resolved.files.items() for p in paths}


def _as_item(unit: dict[str, Any], members: tuple[Member, ...], answer: str = "") -> Item:
    """*unit* as a repo report item, the shape the mark stores read and write."""
    path = next((loc["path"] for loc in unit["locations"] if loc.get("path")), None)
    bucket = unit["size"]["bucket"]
    return Item(
        id=unit["id"],
        section="security" if unit["theme"] == "security" else unit["theme"],
        rule=unit["kind"],
        title_facts={"title": unit["title"]},
        locations=tuple(
            Location(loc["path"], loc.get("line_start"), loc.get("symbol"))
            for loc in unit["locations"]
            if loc.get("path")
        ),
        confidence=unit["confidence"],
        basis=unit["basis"],
        severity="plan",
        effort=bucket if bucket in ("S", "M", "L") else "L",
        link=Link("file", {"path": path}) if path else Link("ownership"),
        prompt=PromptRef("first_look_item"),
        fingerprint=answer,
        members=members,
    )


async def _statuses(c: _Collector) -> None:
    from repowise.core.report.first_look.marks import item_statuses

    if not c.units:
        return
    items = [_as_item(u, m, c.answers.get(u["id"], "")) for u, m in c.units]
    found = await item_statuses(c.report.session, c.report.repository_id, items)
    for unit, _ in c.units:
        unit["status"] = _STATUS.get(found[unit["id"]].status, "open")


def _unit_place(unit: dict[str, Any]) -> tuple[str | None, str | None]:
    loc = (unit.get("locations") or [{}])[0]
    return loc.get("path"), loc.get("symbol")


async def _function_sizes(c: _Collector) -> None:
    """Each function unit's code lines (``facts.function_nloc``), measured as its title
    quotes them, from that function's own stored findings (never every finding on
    its file). A sizer reads it before the span."""
    from sqlalchemy import tuple_

    from repowise.core.analysis.health.worth import measure
    from repowise.core.persistence.models import HealthFinding as H

    wanted = {
        place
        for u, _ in c.units
        for place in [_unit_place(u)]
        if u["theme"] in ("complexity", "performance") and all(place)
    }
    if not wanted:
        return
    rows = await c.report.session.execute(
        select(H.file_path, H.function_name, H.biomarker_type, H.severity, H.details_json).where(
            H.repository_id == c.report.repository_id,
            tuple_(H.file_path, H.function_name).in_(sorted(wanted)),
        )
    )
    by_function: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        found = dict(row._mapping)
        by_function[(found["file_path"], found["function_name"])].append(found)
    for unit, _ in c.units:
        shape = measure(by_function.get(_unit_place(unit), ()))
        if shape.get("nloc"):
            unit["facts"]["function_nloc"] = shape["nloc"]
        if shape.get("ccn"):
            # The function's own CCN, as its title quotes it, not the file's maximum.
            unit["facts"]["ccn"] = shape["ccn"]


async def _look_up_tests(c: _Collector) -> None:
    """Units whose file facts did not walk test reach get the stored reach walk.

    The walk covers the whole import closure, so a file it leaves unreached is
    a claim: no test reaches it. A repository with no test file at all keeps
    ``unknown``: there is nothing to pair by, which is not the same as untested.
    """
    from repowise.core.analysis.test_reach.db import any_tests_reaching, cached_test_files
    from repowise.core.test_paths import is_test_name

    pending = [
        (u, path)
        for u, _ in c.units
        for path in [_unit_place(u)[0]]
        if path and (u.get("tests") or {}).get("basis") == "unknown"
    ]
    if not pending:
        return
    session, repo_id = c.report.session, c.report.repository_id
    if not await cached_test_files(session, repo_id):
        return
    rows = await any_tests_reaching(session, repo_id, sorted({p for _, p in pending}))
    for unit, path in pending:
        row = rows.get(path)
        reached = row.reached if row is not None else None
        found = list(reached.tests) if reached is not None else []
        # A test project's bootstrap or a stub provider reaches the file without
        # testing it (``Startup.cs``): only a file named as a test counts.
        tests = [t for t in found if is_test_name(PurePosixPath(t).name)]
        unit["tests"] = {
            "reaching": tests,
            "basis": "graph",
            "missing": not tests,
            "nearest_test_file": None,
        }
        if tests:
            total = reached.total if len(tests) == len(found) else len(tests)
            unit["facts"]["reaching_tests"] = max(total, len(tests))


async def _churn(ctx: ReportContext) -> tuple[set[str], dict[str, int]]:
    from repowise.core.persistence.crud import get_hotspot_file_paths
    from repowise.core.persistence.models import GitMetadata as G

    fixes = await ctx.session.execute(
        select(G.file_path, G.prior_defect_count).where(
            G.repository_id == ctx.repository_id, G.prior_defect_count > 0
        )
    )
    hotspots = await get_hotspot_file_paths(ctx.session, ctx.repository_id)
    return hotspots, {path: int(n) for path, n in fixes}


async def _collector(
    ctx: ReportContext, finding_precision: FindingPrecision, include: bool
) -> _Collector:
    """An empty collector; the file facts it reads are loaded once per context."""
    from repowise.core.report.first_look.context import load_context

    if "remediation_files" not in ctx._cache:
        ctx._cache["remediation_files"] = await load_context(
            ctx.session, ctx.repository_id, ctx.repo_root
        )
    files = ctx._cache["remediation_files"]
    return _Collector(ctx, finding_precision, await _repo_alias(ctx), files, include)


async def open_secrets(ctx: ReportContext) -> dict[tuple[str, str], int]:
    """Distinct credentials per ``(path, kind)``, without one dismissed or answered.

    Whatever the precision table sizes: the portfolio counts these as risks.
    """
    c = await _collector(ctx, _SizeAll.make(), False)
    await _security(c)
    await _statuses(c)
    return {
        (u["locations"][0]["path"], u["kind"]): int(u["facts"]["extra"]["secrets"])
        for u, _ in c.units
        if u["status"] == "open" and "secrets" in u["facts"]["extra"]
    }


async def _collect(
    ctx: ReportContext, finding_precision: FindingPrecision, include: bool
) -> _Collector:
    c = await _collector(ctx, finding_precision, include)
    c.paths = await _component_paths(ctx)
    c.hotspots, c.fixes = await _churn(ctx)
    for themes, source in SOURCES:
        try:
            async with ctx.session.begin_nested():
                await source(c)
        except Exception:  # one source must not cost the rest of the backlog
            logger.warning("remediation: %s source failed", "/".join(themes), exc_info=True)
            for theme in themes:
                c.observe(theme, "*", "source_unavailable")
    for step in (_function_sizes, _look_up_tests):
        try:
            async with ctx.session.begin_nested():
                await step(c)
        except Exception:  # a missing graph or findings table keeps the units as read
            logger.warning("remediation: %s failed", step.__name__, exc_info=True)
    await _statuses(c)
    return c


async def collect_units(
    ctx: ReportContext, finding_precision: FindingPrecision, *, include_observations: bool = False
) -> tuple[list[Unit], Observations]:
    """Every sold unit of *ctx*'s repository, and the observations not sold.

    Reads stored results only. ``observations["items"]`` is filled only with
    *include_observations*; the counts always are.
    """
    c = await _collect(ctx, finding_precision, include_observations)
    units = cast(list[Unit], [u for u, _ in c.units])
    return units, {"counts": dict(sorted(c.counts.items())), "items": c.items}


async def find_unit_item(
    session: Any, repository_id: str, item_id: str, repo_root: Path | None = None
) -> Item | None:
    """The sold unit *item_id* as a markable item, or ``None`` (:func:`.marks.find_item`)."""
    from repowise.core.persistence.models import Repository
    from repowise.core.workspace.config import member_alias

    repo = await session.get(Repository, repository_id)
    if repo_root is None:
        repo_root = Path(repo.local_path) if repo is not None and repo.local_path else Path(".")
    root = Path(repo_root)
    # Every candidate, whatever table sold it, under each alias a report may
    # have named the repository by: its workspace alias, its name, its folder.
    c = await _collect(ReportContext(session, repository_id, root), _SizeAll.make(), False)
    names = (member_alias(root), repo.name if repo is not None else None, root.name)
    aliases = {a for a in names if a}
    for unit, members in c.units:
        ids = {unit_id(a, unit["theme"], unit["kind"], unit["identity"]) for a in aliases}
        if item_id in ids:
            return _as_item({**unit, "id": item_id}, members, c.answers.get(unit["id"], ""))
    return None


class _SizeAll(FindingPrecision):
    """A table that sells every candidate: a mark may name any unit a report sold."""

    @classmethod
    def make(cls) -> _SizeAll:
        return cls(rows=[], bar={"precision": 0.0, "n": 0}, version=0, source="lookup", sha256="")

    def verdict(self, layer: str, kind: str, language: str | None) -> tuple[str, str]:
        return "sized", "lookup"


__all__ = [
    "KNOWLEDGE_MIN_FILES",
    "STRUCTURE_TYPES",
    "collect_units",
    "find_unit_item",
    "language_of",
    "semver_distance",
    "size",
    "size_ladders",
]
