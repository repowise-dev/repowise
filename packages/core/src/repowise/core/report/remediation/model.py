"""The remediation document: units of work, work packages, a roadmap and a delta.

``repowise report remediation`` turns stored findings into a backlog a team
can size, group and track. This module is the document's shape and its closed
vocabularies. Every other part of :mod:`repowise.core.report.remediation`
(the unit sources, grouping, portfolio, sizer seam, renderers and the delta)
builds or reads documents of this shape and nothing else.

The document is JSON. The TypedDicts below type it for readers and tests;
nothing is converted, so a renderer can read a document written on another
machine. :func:`validate` checks the shape and the vocabularies.
"""

from __future__ import annotations

import hashlib
from typing import Any, Literal, TypedDict, get_args

#: Bumped when a field changes meaning or a required field is added.
REMEDIATION_SCHEMA_VERSION = 1
REMEDIATION_KIND = "remediation"

Theme = Literal[
    "security",
    "dependencies",
    "complexity",
    "performance",
    "structure",
    "dead-code",
    "tests",
    "knowledge",
]
THEMES: tuple[str, ...] = get_args(Theme)

#: How a unit's figures were obtained (a subset of :data:`repowise.core.report.model.BASES`).
UnitBasis = Literal["measured", "inferred"]
UNIT_BASES: tuple[str, ...] = get_args(UnitBasis)

#: A low-confidence unit is never sold, so it has no value here.
UnitConfidence = Literal["high", "medium"]
UNIT_CONFIDENCES: tuple[str, ...] = get_args(UnitConfidence)

#: ``open``, or the mark a reviewer put on it (``repowise mark``). ``false_positive``
#: and ``ack`` take the unit out of the sold scope; it is still counted.
UnitStatus = Literal["open", "ack", "false_positive", "snoozed", "done"]
UNIT_STATUSES: tuple[str, ...] = get_args(UnitStatus)

SizeBucket = Literal["S", "M", "L", "XL"]
SIZE_BUCKETS: tuple[str, ...] = get_args(SizeBucket)

#: Plan step applicability, as the refactoring layer writes it.
Applicability = Literal["mechanical", "judgment"]

#: Phases of the roadmap, in order.
PHASES: dict[int, str] = {
    0: "Contain",
    1: "Quick wins and safety net",
    2: "Reduce risk where change happens",
    3: "Structure, knowledge and low-change areas",
}

#: The rule each dependency edge records.
DependencyRule = Literal[
    "dep.tests_first",
    "dep.dead_first",
    "dep.secrets_first",
    "dep.cycle_before_split",
]
DEPENDENCY_RULES: tuple[str, ...] = get_args(DependencyRule)

Disposition = Literal["invest", "contain", "maintain", "leave"]
DISPOSITIONS: tuple[str, ...] = get_args(Disposition)

#: A baseline unit's state in a re-run (``--baseline``).
DeltaState = Literal[
    "resolved_verified",
    "resolved_removed",
    "open",
    "withdrawn",
    "not_assessed",
    "unknown",
]
DELTA_STATES: tuple[str, ...] = get_args(DeltaState)

#: Calibration status a sizer reports for its profile.
Calibration = Literal["none", "uncalibrated_default", "calibrated"]

#: The verdicts ``finding_precision.yaml`` gives a (layer, kind, language family).
Verdict = Literal["sized", "observation"]


# ---------------------------------------------------------------------------
# Ids
# ---------------------------------------------------------------------------

_UNIT_PREFIX = "ru_"


def unit_id(repo: str, theme: str, kind: str, identity: str) -> str:
    """``ru_`` + 12 hex over ``(repo, theme, kind, identity)``.

    *identity* is the identity the source layer already keeps across runs: the
    health ``finding_identity``, the dead-code ``kind:symbol:path`` ref, the
    security finding id, ``package@target`` for an upgrade, ``type:symbol`` for
    a plan. The id is stable while that identity is.
    """
    raw = "\x1f".join((repo, theme, kind, identity))
    return _UNIT_PREFIX + hashlib.sha256(raw.encode()).hexdigest()[:12]


def _slug(text: str) -> str:
    out = "".join(c if c.isalnum() else "-" for c in text.lower())
    return "-".join(p for p in out.split("-") if p) or "root"


def package_id(
    repo: str, component: str | None, theme: str, n: int | None = None, *, rerun: int | None = None
) -> str:
    """``wp-<repo>-<component>-<theme>[-n][-r<k>]``: deterministic, so a re-run keeps it.

    *n* numbers the parts of a package that was split. *rerun* marks a package
    holding only units new since a baseline (``-r2`` on the first re-run).
    """
    parts = ["wp", _slug(repo), _slug(component or "root"), theme]
    if n is not None:
        parts.append(str(n))
    if rerun is not None:
        parts.append(f"r{rerun}")
    return "-".join(parts)


# ---------------------------------------------------------------------------
# Shapes
# ---------------------------------------------------------------------------


class Location(TypedDict, total=False):
    path: str
    symbol: str | None
    line_start: int | None
    line_end: int | None


class Coverage(TypedDict):
    pct: float | None
    #: ``measured`` (an ingested report), ``direct``, ``reached`` or ``none`` (the graph).
    basis: str


class Facts(TypedDict, total=False):
    """The measured inputs. A key is absent when the source has no value for it."""

    nloc: int
    lines_touched: int
    ccn: int
    callers: int
    dependents: int
    fix_count_6m: int
    churn_90d: int
    hotspot: bool
    coverage: Coverage
    reaching_tests: int
    bus_factor: int
    owner_active: bool
    language: str
    origin: str
    #: Source-specific measured inputs a sizer reads (``sites``, ``secrets``,
    #: ``in_history``, ``semver_distance``, ``members_moved``, ``edges``,
    #: ``basis_paths``, ``lines_removed``, ``symbols_moved``, ``call_sites``).
    extra: dict[str, Any]


class Size(TypedDict):
    #: The fact the bucket was read from, for example ``lines_touched``.
    driver: str
    value: int
    bucket: SizeBucket


class Effort(TypedDict):
    """Hours from a sizer plugin. ``[lo, point, hi]`` with the breakdown that made them."""

    hours: list[float]
    breakdown: dict[str, Any]


class Tests(TypedDict, total=False):
    reaching: list[str]
    basis: str
    missing: bool
    nearest_test_file: str | None


class Plan(TypedDict):
    plan_id: str
    type: str
    applicability: Applicability
    steps: int
    command: str


class Unit(TypedDict):
    id: str
    repo: str
    component: str | None
    theme: Theme
    #: The source kind, for example ``extract_method``, ``unused_export``, ``aws_key``.
    kind: str
    #: The source layer's rule or detector name.
    rule: str
    #: The source layer the unit came from (``security``, ``advisories``,
    #: ``health``, ``performance``, ``refactoring``, ``dead_code``,
    #: ``coverage``, ``test_reach``, ``ownership``). Read by ``finding_precision.yaml``.
    layer: str
    #: The source identity :func:`unit_id` hashed; kept for the delta and for marks.
    identity: str
    title: str
    locations: list[Location]
    facts: Facts
    basis: UnitBasis
    confidence: UnitConfidence
    size: Size
    effort: Effort | None
    #: Evidence lines, never a money figure.
    risk_if_not_done: list[str]
    tests: Tests
    plan: Plan | None
    #: The first concrete edit, when the source names one.
    first_step: str | None
    #: ``safe_to_delete`` for dead code; ``False`` elsewhere.
    safe_to_delete: bool
    status: UnitStatus


class PackageFile(TypedDict):
    path: str
    functions: list[str]
    lines_touched: int


class Dependency(TypedDict):
    package: str
    rule: DependencyRule


class ProtectingTests(TypedDict):
    reaching: int
    top_files: list[str]
    missing: list[str]


class AgentPlans(TypedDict):
    units: list[str]
    #: Share of the package's hours (or size points) those units cover, 0 to 1.
    share: float


class PackageEffort(TypedDict, total=False):
    """Hours when a sizer plugin ran; always the summed size points and bucket counts."""

    hours: list[float] | None
    breakdown: dict[str, Any] | None
    size_points: int
    buckets: dict[str, int]


class PhaseOverride(TypedDict):
    #: The phase the rules gave the package.
    computed: int
    #: The phase the profile asked for. The package's ``phase`` is this, or
    #: later when a package it depends on sits later.
    requested: int


class _PackageOptional(TypedDict, total=False):
    #: Present only when the profile overrode the package's phase.
    phase_override: PhaseOverride
    #: What orders it inside its phase: ``value`` (0 to 4), ``bug_fixes_6m``, ``commits_90d``.
    priority: dict[str, int]
    #: True on the packages the report proposes as the first engagement.
    first_engagement: bool
    #: True on a one-unit package over the grouping maximum: it is planned in stages.
    unsplittable: bool
    #: Packages to schedule alongside: ``{"package", "reason"}``, read from imports
    #: between their files and from files they share. Informational: no phase moves.
    coordinate_with: list[dict[str, str]]


class Package(_PackageOptional):
    id: str
    repo: str
    component: str | None
    theme: Theme
    title: str
    scope: str
    units: list[str]
    files: list[PackageFile]
    effort: PackageEffort
    risk_if_not_done: list[str]
    depends_on: list[Dependency]
    protecting_tests: ProtectingTests
    agent_plans: AgentPlans
    acceptance: list[str]
    phase: int
    #: A declared team (catalog, CODEOWNERS team, ``teams.yaml``), never a person.
    owner_team: str | None
    #: ISO date the next ``--baseline`` run is due, or ``None`` without a start date.
    reassess_after: str | None


class Phase(TypedDict):
    phase: int
    name: str
    packages: list[str]
    #: ``[lo, point, hi]`` hours when sized, else ``None``.
    hours: list[float] | None
    size_points: int


class Observations(TypedDict):
    #: ``"<theme>:<kind>:<reason>" -> count``.
    counts: dict[str, int]
    #: Filled only with ``--include-observations``.
    items: list[dict[str, Any]]


class SizingProfile(TypedDict):
    name: str
    calibration: Calibration
    #: Content hash of the profile file, never its path.
    sha256: str | None


class Sizing(TypedDict):
    #: ``buckets`` (OSS default) or the plugin name.
    sizer: str
    profile: SizingProfile
    #: Every base and multiplier used, so a reader can recompute a package.
    values: dict[str, Any]


class PortfolioRow(TypedDict, total=False):
    repo: str
    nloc: int
    files: int
    languages: list[str]
    health: dict[str, float | None]  # avg, hotspot, worst
    at_risk_share: float | None  # of ``scored_nloc``
    scored_nloc: int
    #: ``None`` for a risk the index holds no evidence on (no advisory file, no git history).
    critical_risks: dict[str, int | None]
    #: ``pct``, ``basis`` (measured, inferred, unresolved), ``share`` when
    #: inferred, and ``reason`` ("not analysed for COBOL") when no production
    #: language has a test convention to pair tests by.
    test_reach: dict[str, Any]
    bus_factor_1_critical: int | None
    activity_90d: dict[str, int]  # commits, authors (counted)
    backlog: dict[str, Any]  # units, packages, hours or size_points
    disposition: Disposition | None
    disposition_basis: str
    #: Where activity and health alone place the repo, before an override or a
    #: declared criticality. ``None`` when either is unknown.
    quadrant: Disposition | None
    coverage_caveat: str | None


class Document(TypedDict):
    schema_version: int
    kind: Literal["remediation"]
    generated_at: str
    generator: dict[str, str]
    scope: dict[str, Any]
    client: str | None
    notice: str
    repos: list[dict[str, Any]]
    portfolio: list[PortfolioRow]
    units: list[Unit]
    observations: Observations
    packages: list[Package]
    quick_wins: list[str]
    roadmap: list[Phase]
    sizing: Sizing
    #: ``finding_precision.yaml`` in force: its version and the rows used.
    finding_precision: dict[str, Any]
    coverage: dict[str, Any]
    sections: list[dict[str, Any]]
    delta: dict[str, Any] | None


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

_DOC_KEYS = tuple(Document.__annotations__)
_UNIT_KEYS = tuple(Unit.__annotations__)
_PACKAGE_KEYS = tuple(sorted(Package.__required_keys__))


def _vocab(errors: list[str], where: str, value: Any, allowed: tuple[Any, ...]) -> None:
    if value not in allowed:
        errors.append(f"{where}: {value!r} not in {allowed}")


def _missing(errors: list[str], where: str, obj: dict[str, Any], keys: tuple[str, ...]) -> None:
    errors.extend(f"{where}: missing {k!r}" for k in keys if k not in obj)


def _check_unit(errors: list[str], unit: dict[str, Any]) -> None:
    where = f"unit {unit.get('id')}"
    _missing(errors, where, unit, _UNIT_KEYS)
    _vocab(errors, f"{where} theme", unit.get("theme"), THEMES)
    _vocab(errors, f"{where} basis", unit.get("basis"), UNIT_BASES)
    _vocab(errors, f"{where} confidence", unit.get("confidence"), UNIT_CONFIDENCES)
    _vocab(errors, f"{where} status", unit.get("status"), UNIT_STATUSES)
    _vocab(errors, f"{where} bucket", (unit.get("size") or {}).get("bucket"), SIZE_BUCKETS)


def _check_package(
    errors: list[str], pkg: dict[str, Any], unit_ids: set[str], package_ids: set[str]
) -> None:
    where = f"package {pkg.get('id')}"
    _missing(errors, where, pkg, _PACKAGE_KEYS)
    _vocab(errors, f"{where} theme", pkg.get("theme"), THEMES)
    _vocab(errors, f"{where} phase", pkg.get("phase"), tuple(PHASES))
    errors.extend(f"{where}: unknown unit {u}" for u in pkg.get("units", ()) if u not in unit_ids)
    for dep in pkg.get("depends_on", ()):
        _vocab(errors, f"{where} dependency rule", dep.get("rule"), DEPENDENCY_RULES)
        if dep.get("package") not in package_ids:
            errors.append(f"{where}: depends on unknown package {dep.get('package')}")


def validate(document: dict[str, Any]) -> list[str]:
    """Every shape or vocabulary error in *document*; empty when it is valid."""
    errors: list[str] = []
    _missing(errors, "document", document, _DOC_KEYS)
    if document.get("kind") != REMEDIATION_KIND:
        errors.append(f"document: kind {document.get('kind')!r} is not {REMEDIATION_KIND!r}")
    if document.get("schema_version") != REMEDIATION_SCHEMA_VERSION:
        errors.append(f"document: schema_version {document.get('schema_version')!r}")
    units = document.get("units") or []
    packages = document.get("packages") or []
    unit_ids = {u.get("id") for u in units}
    package_ids = {p.get("id") for p in packages}
    if len(unit_ids) != len(units):
        errors.append("document: duplicate unit ids")
    if len(package_ids) != len(packages):
        errors.append("document: duplicate package ids")
    for unit in units:
        _check_unit(errors, unit)
    for pkg in packages:
        _check_package(errors, pkg, unit_ids, package_ids)
    errors.extend(
        f"quick_wins: unknown unit {u}" for u in document.get("quick_wins", ()) if u not in unit_ids
    )
    for row in document.get("portfolio", ()):
        if row.get("disposition") is not None:
            _vocab(errors, f"portfolio {row.get('repo')}", row["disposition"], DISPOSITIONS)
    return errors


__all__ = [
    "DELTA_STATES",
    "DEPENDENCY_RULES",
    "DISPOSITIONS",
    "PHASES",
    "REMEDIATION_KIND",
    "REMEDIATION_SCHEMA_VERSION",
    "SIZE_BUCKETS",
    "THEMES",
    "UNIT_BASES",
    "UNIT_CONFIDENCES",
    "UNIT_STATUSES",
    "Document",
    "Package",
    "Unit",
    "package_id",
    "unit_id",
    "validate",
]
