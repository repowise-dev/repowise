"""Re-score a file's git-derived markers without re-reading its source.

An update only walks the files whose bytes changed, so every other file kept
whatever its history markers said at the last full index — a file could sit at
"bug-fixed 9 times recently" long after the fixes stopped, and its score with
it. These markers read git metadata, which the update refreshes for the whole
repository anyway, so they can be re-evaluated for untouched files at the cost
of a dictionary lookup.

``function_hotspot`` reads the changes of each function, which the index keeps
(``function_churn``), so it follows the repository's bar here too. An index from
before those counts were kept has none, and its findings stay as stored.
``code_age_volatility`` is missing on purpose: it needs a blame index and a parse,
so it keeps its stored findings until the file itself changes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from itertools import compress
from typing import Any

from .biomarker_names import canonical_biomarker
from .biomarkers.base import BiomarkerResult, FileContext
from .complexity.languages import has_health_dialect
from .finding_identity import finding_public_id
from .function_churn import FileChurn, read_candidates
from .governance import GOVERNANCE_BIOMARKERS
from .marks import is_false_positive
from .models import HealthFindingData, Severity
from .rows import detail_map, field
from .scoring import attach_impacts, file_score_fields, remap_severities, score_file

#: History markers whose whole input is the file's git metadata.
REFRESHABLE_MARKERS: frozenset[str] = frozenset(
    {
        "change_entropy",
        "churn_risk",
        "co_change_scatter",
        "developer_congestion",
        "hidden_coupling",
        "knowledge_loss",
        "ownership_risk",
        "prior_defect",
    }
)

#: History markers that read a per-line blame index, which is never persisted.
BLAME_MARKERS: frozenset[str] = frozenset({"code_age_volatility", "function_hotspot"})


def refreshed_markers(function_churn: Mapping[str, FileChurn] | None) -> frozenset[str]:
    """The markers a refresh judges again, given the function changes the index has."""
    if function_churn is None:
        return REFRESHABLE_MARKERS
    from .biomarkers.function_hotspot import BIOMARKER

    return REFRESHABLE_MARKERS | {BIOMARKER.name}


@dataclass
class RefreshedFile:
    """One file's re-scored findings and the numbers that follow from them."""

    file_path: str
    findings: list[HealthFindingData]
    # Every number below is ``None`` for a file whose language health has no
    # dialect for (``file_score_fields``).
    score: float | None
    defect_score: float | None
    maintainability_score: float | None
    performance_score: float | None
    structure_deduction: float | None
    history_deduction: float | None


def _analysed(language: str, metric: Any) -> bool:
    """Whether the file's numbers are measurements.

    Decided by the language when the graph knows it. A file with no graph node
    keeps what its stored row says, so a missing language never wipes the
    score of a file that was walked.
    """
    if language:
        return has_health_dialect(language)
    return field(metric, "score", None) is not None


def as_biomarker_result(finding: Any) -> BiomarkerResult:
    """Lift a stored finding back into the shape the scorer takes.

    Everything the scorer reads was stored: the biomarker type, the severity
    that indexes the deduction table, and — for ``coverage_gradient``, the one
    marker whose magnitude is continuous rather than banded — the magnitude
    itself, which the detector writes into its own details rounded to 4dp. So
    a replayed score matches the original well inside the 2dp it is shown at.
    """
    details = detail_map(finding)
    raw = details.get("deduction")
    return BiomarkerResult(
        biomarker_type=canonical_biomarker(field(finding, "biomarker_type", "")),
        severity=Severity(field(finding, "severity", Severity.LOW)),
        function_name=field(finding, "function_name"),
        line_start=field(finding, "line_start"),
        line_end=field(finding, "line_end"),
        details=details,
        reason=field(finding, "reason", "") or "",
        deduction=float(raw) if isinstance(raw, int | float) else None,
    )


def refresh_history(
    *,
    metrics: list[Any],
    findings_by_path: dict[str, list[Any]],
    git_meta_by_path: dict[str, dict],
    languages: dict[str, str],
    repo_active_contributors_90d: int | None = None,
    config: dict | None = None,
    function_churn: Mapping[str, FileChurn] | None = None,
    repo_function_mod_p80: int | None = None,
) -> list[RefreshedFile]:
    """Re-run the git-only markers over *metrics* and rescore each file.

    Findings outside :func:`refreshed_markers` are carried through untouched,
    so a file keeps every structural finding the last parse produced. The whole
    set then goes back through the shared scorer rather than having the
    organizational total patched in place: that category is capped across all
    of its markers at once, refreshed and kept alike.

    *config* is the analyzer config a full index scores under, so a marker it
    switches off or relabels is treated the same here.

    *function_churn* is every file's stored function changes and
    *repo_function_mod_p80* the bar they give; ``None`` for the first leaves
    ``function_hotspot`` as stored.
    """
    # Every update imports this module, and most re-judge nothing: the detectors load here.
    from .biomarkers.registry import registered_biomarkers
    from .file_evaluator import _RunConfig  # it imports this module

    run = _RunConfig.read(config)
    markers = refreshed_markers(function_churn)
    detectors = [b for b in registered_biomarkers() if b.name in markers]
    out: list[RefreshedFile] = []

    for metric in metrics:
        path = field(metric, "file_path", "")
        git_meta = git_meta_by_path.get(path)
        if not git_meta:
            continue

        ctx = FileContext(
            file_path=path,
            language=languages.get(path, ""),
            nloc=int(field(metric, "nloc", 0) or 0),
            has_test_file=bool(field(metric, "has_test_file", False)),
            module=field(metric, "module"),
            # The stored row's flag; ``None`` on an older row falls back to the path.
            is_test=field(metric, "is_test", None),
            git_meta=git_meta,
            repo_active_contributors_90d=repo_active_contributors_90d,
            hotspot_candidates=read_candidates((function_churn or {}).get(path, ())),
            repo_function_mod_p80=repo_function_mod_p80,
        )

        disabled = run.file_disabled(path)
        fresh: list[BiomarkerResult] = []
        for detector in detectors:
            if detector.name in disabled:
                continue
            try:
                fresh.extend(detector.detect(ctx))
            except Exception:
                continue
        fresh = remap_severities(fresh, run.file_severity_overrides(path))
        out.append(
            replace_markers(metric, findings_by_path.get(path, []), markers, fresh, ctx.language)
        )
    return out


def replace_markers(
    metric: Any,
    stored_findings: list[Any],
    markers: frozenset[str],
    fresh: list[BiomarkerResult],
    language: str,
) -> RefreshedFile:
    """The file behind *metric* with its stored *markers* replaced by *fresh*, rescored.

    A false positive stays in the findings with no impact. A fresh finding is one
    when its stored row was marked so.
    """
    path = field(metric, "file_path", "")
    marked = {field(f, "public_id", None) for f in stored_findings if is_false_positive(f)}
    kept: list[BiomarkerResult] = []
    counted: list[bool] = []
    governance: list[HealthFindingData] = []
    for stored in stored_findings:
        marker = field(stored, "biomarker_type", "")
        if marker in markers:
            continue
        if marker in GOVERNANCE_BIOMARKERS:
            # Produced by a later pass that deducts nothing. Scoring them
            # here would invent a deduction and charge it to the capped
            # organizational category; dropping them would delete findings
            # this pass has no business deciding about.
            governance.append(_carry(stored, path))
            continue
        kept.append(as_biomarker_result(stored))
        counted.append(not is_false_positive(stored))

    results = kept + fresh
    rescored = attach_impacts(results, [0.0] * len(results), language)
    for finding in rescored:
        finding.file_path = path
    counted += [not marked or finding_public_id(f) not in marked for f in rescored[len(kept) :]]
    scores, deductions = score_file(compress(results, counted), language)
    for finding, deduction in zip(compress(rescored, counted), deductions, strict=True):
        finding.health_impact = round(deduction, 3)
    numbers = file_score_fields(_analysed(language, metric), scores, rescored)
    rescored.extend(governance)
    return RefreshedFile(file_path=path, findings=rescored, **numbers)


def _carry(stored: Any, path: str) -> HealthFindingData:
    """A stored finding re-emitted unchanged, so a rewrite does not lose it."""
    return HealthFindingData(
        biomarker_type=field(stored, "biomarker_type", ""),
        severity=Severity(field(stored, "severity", Severity.LOW)),
        file_path=path,
        function_name=field(stored, "function_name"),
        line_start=field(stored, "line_start"),
        line_end=field(stored, "line_end"),
        details=detail_map(stored),
        health_impact=float(field(stored, "health_impact", 0.0) or 0.0),
        reason=field(stored, "reason", "") or "",
        dimension=field(stored, "dimension", "defect") or "defect",
    )


def active_contributors(git_meta_by_path: dict[str, dict]) -> int | None:
    """Repo-wide active-contributor count over stored git metadata."""
    from ...ingestion.git_indexer.enrich import count_active_contributors

    try:
        return count_active_contributors(list(git_meta_by_path.values()))
    except Exception:
        return None


def git_meta_rows_to_map(rows: Any) -> dict[str, dict]:
    """``{path: metadata dict}`` from stored ``GitMetadata`` rows.

    The detectors read git metadata as a mapping, which is how the indexer
    hands it to the engine, so ORM rows are flattened to the same shape.
    """
    from repowise.core.persistence.crud.git import git_metadata_dict

    out: dict[str, dict] = {}
    for row in rows:
        meta = git_metadata_dict(row)
        path = meta.get("file_path")
        if path:
            out[str(path)] = meta
    return out
