"""Per-component figures folded from per-file facts the index already holds.

Sync, no I/O. Every figure carries ``basis`` (``measured``, ``inferred`` or
``unavailable``) and a ``method`` saying what it rests on. The arithmetic is
the existing one: health is :func:`module_rollups` over the component's files,
the bus factor is the repository truck factor (:func:`truck_factor`) taken
over the component's files. Health and dead code leave out files in languages
:data:`LANGUAGE_GATES` holds back on that layer, the same registry the
``ungated`` SQL filter reads, and say how many. Dead code also leaves out
files in languages no pass judges (``NOT_JUDGED_LANGUAGES``), so their zero is
never a count. No figure names a person.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from repowise.core.analysis.dead_code.serving import NOT_JUDGED_LANGUAGES
from repowise.core.analysis.finding_registry import gate_for, language_of
from repowise.core.analysis.health.aggregation import module_rollups
from repowise.core.analysis.health.queue.eligibility import path_verdict
from repowise.core.analysis.health.rows import field
from repowise.core.analysis.held_origins import counts_as_hotspot
from repowise.core.analysis.owners import people_resolver
from repowise.core.analysis.ownership_concentration import owned_files, truck_factor
from repowise.core.ingestion.languages.registry import REGISTRY

_TOP_HOTSPOTS = 5
#: Below this many owned files a truck factor is an anecdote, not a measure.
_MIN_OWNED_FILES = 5
#: Git rows of these are read for history alone, so no figure counts them.
_NOT_SOURCE = "(documents, data and config files are not counted)"


def rollup_component(
    files: Iterable[str],
    *,
    test_files: set[str],
    git_rows: Mapping[str, Mapping[str, Any]],
    health_rows: Mapping[str, Any],
    dead_rows: Iterable[tuple[str, int | None]],
    dead_code_ran: bool,
    dead_need_a_look: Iterable[str] = (),
) -> dict[str, Any]:
    """Figures for one component from rows keyed by file path. *git_rows* hold source
    files only (``crud.git.code_file_rows``). *dead_rows* are the
    listed dead-code findings, *dead_need_a_look* the path of each one the list
    leaves out."""
    paths = list(files)
    production = [p for p in paths if p not in test_files]
    return {
        "file_count": len(paths),
        "health": _health(paths, health_rows),
        "hotspots": _hotspots(paths, git_rows, health_rows),
        "bus_factor": _bus_factor(paths, git_rows),
        "test_reach": _test_reach(production, health_rows),
        "dead_code": _dead_code(
            production, health_rows, dead_rows, dead_need_a_look, dead_code_ran
        ),
    }


def _unavailable(reason: str) -> dict[str, Any]:
    return {"basis": "unavailable", "reason": reason}


def _gated_note(count: int) -> str:
    return f"; {count} file(s) in gated languages excluded" if count else ""


def _health(paths: list[str], health_rows: Mapping[str, Any]) -> dict[str, Any]:
    present = [p for p in paths if p in health_rows]
    gated = {p for p in present if gate_for("health", p)}
    rows = [
        {
            "file_path": p,
            "score": field(health_rows[p], "score", None),
            "nloc": field(health_rows[p], "nloc", 0),
            "is_test": field(health_rows[p], "is_test", None),
            "code_origin": field(health_rows[p], "code_origin", None),
            "module": "component",
        }
        for p in present
        if p not in gated
    ]
    rolled = module_rollups(rows)
    if not rolled:
        if gated:
            out = _unavailable("every scored file is in a language health is held back on")
            out["gated_files"] = len(gated)
            return out
        return _unavailable("no file in this component has a health score")
    top = rolled[0]
    return {
        "average": top["average_health"],
        "scored_files": top["file_count"],
        "gated_files": len(gated),
        "worst_path": top["worst_performer_path"],
        "worst_score": top["worst_performer_score"],
        "basis": "measured",
        "method": "NLOC-weighted average of file health scores (1-10)" + _gated_note(len(gated)),
    }


def _counted_hotspot(row: Mapping[str, Any], health_rows: Mapping[str, Any]) -> bool:
    """A hotspot the hotspot list shows: flagged, and its stored origin not held
    (tests, generated and vendored code and the like), as every hotspot count reads it."""
    path = row["file_path"]
    health = health_rows.get(path)
    return counts_as_hotspot(
        row.get("is_hotspot"),
        field(health, "code_origin", None) if health is not None else None,
        field(health, "is_test", None) if health is not None else None,
        unscored_path=path if health is None else None,
    )


def _hotspots(
    paths: list[str],
    git_rows: Mapping[str, Mapping[str, Any]],
    health_rows: Mapping[str, Any],
) -> dict[str, Any]:
    rows = [git_rows[p] for p in paths if p in git_rows]
    if not rows:
        return _unavailable(f"no source file here has indexed git history {_NOT_SOURCE}")
    hot = sorted(
        (r for r in rows if _counted_hotspot(r, health_rows)),
        key=lambda r: (-(r.get("temporal_hotspot_score") or 0.0), r["file_path"]),
    )
    return {
        "count": len(hot),
        "top": [r["file_path"] for r in hot[:_TOP_HOTSPOTS]],
        "basis": "measured",
        "method": (
            "files git history flags as hotspots (high recent churn), test, generated, "
            "vendored, build, example and data files left out"
        ),
    }


def _bus_factor(paths: list[str], git_rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    rows = [git_rows[p] for p in paths if p in git_rows]
    owned_rows = owned_files(rows, people_resolver(rows))
    value = truck_factor(owned_rows)
    if value is None:
        return _unavailable(f"no source file here has a known primary owner {_NOT_SOURCE}")
    owned = owned_rows.owned_total
    out: dict[str, Any] = {
        "value": value,
        "owned_files": owned,
        "file_count": len(paths),
        "coverage": round(owned / len(paths), 2) if paths else 0.0,
        "single_owner_files": owned_rows.single_owner_files,
        "basis": "measured",
        "method": "fewest primary owners who together own over half the owned files",
    }
    if owned < _MIN_OWNED_FILES:
        out["basis"] = "inferred"
        out["note"] = f"only {owned} owned file(s); too few for a stable figure"
    return out


def _is_production_code(path: str, row: Any) -> bool:
    """Code of the product by Fix first's scope: no vendored, generated or tooling
    file, and none a test cannot name (SQL, a Dockerfile)."""
    origin = field(row, "code_origin", None)
    return (
        language_of(path) in _CODE
        and path_verdict(path, field(row, "is_test", None), origin=origin).eligible
    )


def _test_reach(production: list[str], health_rows: Mapping[str, Any]) -> dict[str, Any]:
    rows = [
        health_rows[p]
        for p in production
        if p in health_rows and _is_production_code(p, health_rows[p])
    ]
    if not rows:
        if any(p not in health_rows and language_of(p) in _CODE for p in production):
            return _unavailable("health analysis has not recorded test pairing for these files")
        return _unavailable("no production code file in this component")
    reached = sum(1 for r in rows if field(r, "has_test_file", False))
    out: dict[str, Any] = {
        "reached_files": reached,
        "production_files": len(rows),
        "share": round(reached / len(rows), 2),
        "basis": "inferred",
        "method": (
            "a test imports the file (directly or through a re-export barrel) or is "
            "named for it, the file holds inline tests, or a test reaches it in the "
            "call graph"
        ),
    }
    measured = [r for r in rows if field(r, "line_coverage_pct", None) is not None]
    if measured:
        weight = sum(max(int(field(r, "nloc", 0) or 0), 1) for r in measured)
        pct = (
            sum(
                float(field(r, "line_coverage_pct")) * max(int(field(r, "nloc", 0) or 0), 1)
                for r in measured
            )
            / weight
        )
        out["line_coverage"] = {
            "pct": round(pct, 1),
            "measured_files": len(measured),
            "basis": "measured",
            "method": "NLOC-weighted line coverage from ingested coverage reports",
        }
    return out


_CODE = REGISTRY.code_languages()


def _no_judged_files(unjudged: int, gated: int) -> dict[str, Any]:
    """Dead code for a component none of whose production files is served."""
    if not (unjudged or gated):
        return _unavailable("the component has no production files")
    out = _unavailable(
        "every production file is in a language dead code does not judge or holds back"
        if unjudged and gated
        else "every production file is in a language dead code does not judge"
        if unjudged
        else "every production file is in a language dead code is held back on"
    )
    out["gated_files"] = gated
    if unjudged:
        out["not_judged_files"] = unjudged
    return out


def _dead_code(
    production: list[str],
    health_rows: Mapping[str, Any],
    dead_rows: Iterable[tuple[str, int | None]],
    need_a_look: Iterable[str],
    ran: bool,
) -> dict[str, Any]:
    if not ran:
        return _unavailable("dead-code analysis has not run for this repository")
    unjudged = {p for p in production if language_of(p) in NOT_JUDGED_LANGUAGES}
    gated = {p for p in production if p not in unjudged and gate_for("dead_code", p)}
    served = [p for p in production if p not in gated and p not in unjudged]
    # Beside unjudged code, files in no code language (JCL, YAML) are no
    # judged population either: their zero would read as a clean component.
    if not served or (unjudged and not any(language_of(p) in _CODE for p in served)):
        return _no_judged_files(len(unjudged), len(gated))
    in_served = set(served)
    findings = [(p, lines) for p, lines in dead_rows if p in in_served]
    nloc = sum(int(field(health_rows[p], "nloc", 0) or 0) for p in served if p in health_rows)
    out = {
        "findings": len(findings),
        "files_with_findings": len({p for p, _ in findings}),
        "lines": sum(int(lines or 0) for _, lines in findings),
        "gated_files": len(gated),
        "basis": "inferred",
        "method": "static reachability findings"
        + _gated_note(len(gated))
        + (
            f"; {len(unjudged)} file(s) in languages it does not judge excluded" if unjudged else ""
        ),
    }
    if rest := sum(1 for p in need_a_look if p in in_served):
        out["need_a_look"] = rest
    if unjudged:
        out["not_judged_files"] = len(unjudged)
    if nloc:
        out["share_of_nloc"] = round(min(out["lines"] / nloc, 1.0), 3)
    return out
