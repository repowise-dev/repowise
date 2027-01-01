"""Typed occurrences between two consecutive same-stamp component snapshots.

Pure: two ``{component: facts}`` maps in, ``(kind, component, subject,
evidence)`` tuples out. A component diffs only when it exists in both runs
with the same definition (paths, root, source), so a re-drawn component
never reads as its facts moving. Every rule prefers a miss over a false
hit: it needs a measured basis on both sides and a size floor.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from .model import REPO_ROW

#: Criticality levels a "critical component" rule applies to.
CRITICAL_LEVELS = frozenset({"high", "critical"})

#: Below this many owned files ownership figures are anecdotes.
MIN_OWNED_FILES = 5
#: Main-owner sets this dissimilar (Jaccard) count as a shift.
OWNERSHIP_SHIFT_JACCARD = 0.5
#: Dead code must grow by both of these to count.
DEAD_CODE_MIN_FINDINGS = 5
DEAD_CODE_MIN_RATIO = 0.25
#: Test reach must fall by this share, and by more than one file, over at least this many
#: production files. The file floor keeps one new untested file on a small component quiet.
TEST_REACH_MIN_DROP = 0.10
TEST_REACH_MIN_FILES = 5
#: Measured line coverage must fall by this many points.
LINE_COVERAGE_MIN_DROP = 5.0

#: ``(kind, component, subject, evidence)``; component None for a
#: repository-wide kind, whose evidence names its ``severity``.
Occurrence = tuple[str, str | None, str, dict[str, Any]]


def diff_snapshots(
    previous: Mapping[str, Mapping[str, Any]], current: Mapping[str, Mapping[str, Any]]
) -> list[Occurrence]:
    """Every occurrence between *previous* and *current*, in a stable order."""
    out: list[Occurrence] = []
    for name in sorted(current):
        if name == REPO_ROW:  # repository-wide facts: :func:`repo_occurrences`
            continue
        before, after = previous.get(name), current[name]
        if before is None or before.get("definition") != after.get("definition"):
            continue
        for rule in _RULES:
            out.extend((kind, name, subject, ev) for kind, subject, ev in rule(before, after))
    return out


def contract_occurrences(
    component: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> list[Occurrence]:
    """The contract rule alone, for one component's facts at two runs."""
    return [(kind, component, subject, ev) for kind, subject, ev in _contracts(before, after)]


def _get(facts: Mapping[str, Any], key: str) -> dict[str, Any]:
    value = facts.get(key)
    return value if isinstance(value, dict) else {}


def _same_key(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """Owner digests compare only when both runs used the same digest key."""
    return bool(before.get("key_id")) and before.get("key_id") == after.get("key_id")


def _ownership(before: Mapping[str, Any], after: Mapping[str, Any]) -> Iterator[tuple]:
    if not _same_key(before, after):
        return
    was, now = before.get("declared_owner_key"), after.get("declared_owner_key")
    if was and now and was != now:
        ev: dict[str, Any] = {"basis": "declared"}
        # Group refs are named; any other owner is reported as changed, unnamed.
        if before.get("declared_owner"):
            ev["previous_owner"] = before["declared_owner"]
        if after.get("declared_owner"):
            ev["owner"] = after["declared_owner"]
        yield "ownership_shift", "declared", ev
        return
    a, b = _get(before, "ownership"), _get(after, "ownership")
    if min(a.get("owned_files", 0), b.get("owned_files", 0)) < MIN_OWNED_FILES:
        return
    old, new = set(a.get("main_owners") or ()), set(b.get("main_owners") or ())
    # New snapshots identify the whole tie at the cutoff. Remove those
    # identities from both comparisons, including a legacy snapshot without
    # the tie fact; its alphabetically selected member is not a real shift.
    tied = set(a.get("margin_tied_owners") or ()) | set(b.get("margin_tied_owners") or ())
    stable_old, stable_new = old - tied, new - tied
    if stable_old and stable_new and len(stable_old & stable_new) / len(stable_old | stable_new) < OWNERSHIP_SHIFT_JACCARD:
        yield "ownership_shift", "observed", {
            "basis": "observed",
            "main_owners_before": len(old),
            "main_owners_after": len(new),
            "main_owners_kept": len(old & new),
            "owned_files": b["owned_files"],
        }


def _owner_inactive(before: Mapping[str, Any], after: Mapping[str, Any]) -> Iterator[tuple]:
    a, b = _get(before, "ownership"), _get(after, "ownership")
    if not _same_key(before, after) or not b.get("main_owners") or b.get("recent_capped"):
        return
    if b.get("owned_files", 0) < MIN_OWNED_FILES or a.get("main_owners") != b.get("main_owners"):
        return
    # Others still change it: a quiet component is stable, not abandoned.
    if b.get("recent_commits", 0) == 0:
        return
    if a.get("active_main_owners", 0) > 0 and b.get("active_main_owners") == 0:
        yield "owner_inactive", "", {
            "basis": "observed",
            "main_owners": len(b.get("main_owners") or ()),
            "window_days": b.get("window_days"),
            "recent_commits": b.get("recent_commits"),
        }


def _bus_factor(before: Mapping[str, Any], after: Mapping[str, Any]) -> Iterator[tuple]:
    if after.get("criticality") not in CRITICAL_LEVELS:
        return
    a, b = _get(before, "bus_factor"), _get(after, "bus_factor")
    if a.get("basis") != "measured" or b.get("basis") != "measured":
        return
    if b["value"] < a["value"]:
        yield "bus_factor_drop", "", {
            "basis": "measured",
            "previous": a["value"],
            "value": b["value"],
            "owned_files": b.get("owned_files"),
        }


def _hotspots(before: Mapping[str, Any], after: Mapping[str, Any]) -> Iterator[tuple]:
    old = set(before.get("hotspots") or ())
    new = sorted(set(after.get("hotspots") or ()) - old)
    if new:
        yield "new_hotspot", ",".join(new), {
            "basis": "measured",
            "files": new,
            "hotspots_before": len(old),
            "hotspots_after": len(after.get("hotspots") or ()),
        }


def _contracts(before: Mapping[str, Any], after: Mapping[str, Any]) -> Iterator[tuple]:
    a, b = _get(before, "contracts"), _get(after, "contracts")
    if a.get("basis") != "measured" or b.get("basis") != "measured":
        return
    old, new = a.get("provided") or {}, b.get("provided") or {}
    for cid in sorted(set(new) - set(old)):
        yield "contract_added", cid, {"basis": "measured", "contract_id": cid}
    for cid in sorted(set(old) - set(new)):
        if old[cid] > 0:  # gone with nobody reading it is a removal, not a break
            yield "contract_broken", cid, {
                "basis": "measured",
                "contract_id": cid,
                "consumers": old[cid],
            }


def _decisions(before: Mapping[str, Any], after: Mapping[str, Any]) -> Iterator[tuple]:
    old = set(_get(before, "decisions").get("stale") or ())
    for did in sorted(set(_get(after, "decisions").get("stale") or ()) - old):
        yield "decision_stale", did, {"basis": "measured", "decision_id": did}


def _dead_code(before: Mapping[str, Any], after: Mapping[str, Any]) -> Iterator[tuple]:
    a, b = _get(before, "dead_code"), _get(after, "dead_code")
    if "findings" not in a or "findings" not in b:
        return
    grew = b["findings"] - a["findings"]
    if grew >= DEAD_CODE_MIN_FINDINGS and grew >= DEAD_CODE_MIN_RATIO * max(a["findings"], 1):
        yield "dead_code_growth", "", {
            "basis": b.get("basis"),
            "previous_findings": a["findings"],
            "findings": b["findings"],
            "previous_lines": a.get("lines"),
            "lines": b.get("lines"),
        }


def _test_reach(before: Mapping[str, Any], after: Mapping[str, Any]) -> Iterator[tuple]:
    a, b = _get(before, "test_reach"), _get(after, "test_reach")
    if "share" not in a or "share" not in b:
        return
    if min(a["production_files"], b["production_files"]) < TEST_REACH_MIN_FILES:
        return
    ev: dict[str, Any] = {}
    drop = round(a["share"] - b["share"], 3)
    if drop >= TEST_REACH_MIN_DROP and round(drop * b["production_files"], 3) > 1:
        ev.update(
            basis=b.get("basis"),
            previous_share=a["share"],
            share=b["share"],
            production_files=b["production_files"],
        )
    la, lb = a.get("line_coverage") or {}, b.get("line_coverage") or {}
    if "pct" in la and "pct" in lb and round(la["pct"] - lb["pct"], 3) >= LINE_COVERAGE_MIN_DROP:
        ev["line_coverage"] = {"basis": "measured", "previous_pct": la["pct"], "pct": lb["pct"]}
    if ev:
        yield "test_reach_drop", "", ev


_RULES = (
    _ownership,
    _owner_inactive,
    _bus_factor,
    _hotspots,
    _contracts,
    _decisions,
    _dead_code,
    _test_reach,
)

#: Bands a file may drop into for a health regression, worst first, and the
#: values of ``events.health_regression_band``. Excellent and Good share one
#: green and "a 7 is not a warning" (``health.grading``), so a move inside the
#: green is never one.
REGRESSION_BANDS = ("at_risk", "needs_work", "fair")
#: The mildest band that fires unless the repository sets another.
DEFAULT_REGRESSION_BAND = "needs_work"
#: Event severity of a file that dropped into each band.
BAND_SEVERITY = {"at_risk": "high", "needs_work": "medium", "fair": "low"}


def repo_occurrences(
    previous: Mapping[str, Any] | None,
    current: Mapping[str, Any] | None,
    renames: Mapping[str, str] | None = None,
) -> list[Occurrence]:
    """The file-level occurrences between two runs' repository rows: each
    tracked security or health finding the earlier run did not hold. *renames*
    maps old paths to new, so a finding that moved with its file is not new."""
    if not previous or not current:
        return []
    moved_from = {new: old for old, new in (renames or {}).items()}
    out: list[Occurrence] = []
    for fact, rule in (("security", _new_security), ("health", _new_health)):
        found = rule(_get(previous, fact), _get(current, fact), moved_from)
        out.extend((kind, None, subject, ev) for kind, subject, ev in found)
    return out


def _new_findings(
    a: Mapping[str, Any],
    b: Mapping[str, Any],
    moved_from: Mapping[str, str],
    identity: Callable[[list[Any]], tuple],
) -> list[tuple[str, list[Any]]]:
    """Findings *b* holds and *a* did not, when both were measured in full
    under one version (a scanner or identity bump re-keys every finding).

    Keys hold the path, so a renamed file's findings all get new ones. Each
    that pairs with a finding gone from the old path, by *identity* (what the
    finding is, path aside), is the same finding moved. Ceiling: a health
    finding's identity is its marker and function, so one swapped for another
    of the same marker in the same function of a renamed file is missed.
    """
    if a.get("basis") != "measured" or b.get("basis") != "measured":
        return []
    if a.get("version") != b.get("version"):
        return []
    old, new = a.get("findings") or {}, b.get("findings") or {}
    gone = Counter((old[key][2], identity(old[key])) for key in set(old) - set(new))
    out = []
    for key in sorted(set(new) - set(old)):
        before = (moved_from.get(new[key][2]), identity(new[key]))
        if gone[before] > 0:
            gone[before] -= 1
        else:
            out.append((key, new[key]))
    return out


def _new_security(
    a: Mapping[str, Any], b: Mapping[str, Any], moved_from: Mapping[str, str]
) -> Iterator[tuple]:
    # The matched text and its snippet stay out: the key is all a consumer needs.
    new = _new_findings(a, b, moved_from, lambda f: (f[0], *f[4:]))
    for key, (kind, severity, path, line, _content) in new:
        yield (
            "security_finding_introduced",
            key,
            {
                "basis": "measured",
                "severity": severity,
                "finding_kind": kind,
                "file": path,
                "line": line,
            },
        )


def _new_health(
    a: Mapping[str, Any], b: Mapping[str, Any], moved_from: Mapping[str, str]
) -> Iterator[tuple]:
    new = _new_findings(a, b, moved_from, lambda f: (f[0], f[3]))
    for public_id, (marker, severity, path, function) in new:
        yield (
            "health_regression",
            f"finding:{public_id}",
            {
                "basis": "measured",
                "reason": "high_finding",
                "severity": severity,
                "finding_id": public_id,
                "marker": marker,
                "file": path,
                "function": function,
            },
        )


def band_drops(
    previous: Mapping[str, float],
    current: Mapping[str, float],
    origins: Mapping[str, str],
    threshold: str = DEFAULT_REGRESSION_BAND,
) -> list[Occurrence]:
    """Production files of *current* that dropped a band into *threshold* (one
    of :data:`REGRESSION_BANDS`) or worse since *previous* (two
    ``{path: score}`` maps). A file new since *previous* has no band to drop
    from."""
    from repowise.core.analysis.health.grading import BAND_ORDER, band_for

    rank = {band: i for i, band in enumerate(BAND_ORDER)}
    out: list[Occurrence] = []
    for path in sorted(current):
        if path not in previous or origins.get(path) != "production":
            continue
        was, now = band_for(previous[path]), band_for(current[path])
        if rank[now] <= rank[threshold] and rank[now] < rank[was]:
            out.append(
                (
                    "health_regression",
                    None,
                    f"band:{path}",
                    {
                        "basis": "measured",
                        "reason": "band_drop",
                        "severity": BAND_SEVERITY[now],
                        "file": path,
                        "previous_band": was,
                        "band": now,
                        "previous_score": previous[path],
                        "score": current[path],
                    },
                )
            )
    return out
