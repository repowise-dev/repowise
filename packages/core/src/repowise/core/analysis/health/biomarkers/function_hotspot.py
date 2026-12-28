"""Function Hotspot — functions that are both complex and frequently modified.

File-level hotspot misses the case where one file has a stable scaffold
plus a single hot, ugly function. The engine projects the per-line blame
onto each function's line range and hands over the functions that changed
often enough (``ctx.hotspot_candidates``, see ``function_churn``).

Without a blame index (the ESSENTIAL git tier) there are no candidates and
no findings. The same holds when the repo-wide p80 is unknown (no function
was changed).

The churn bar is ``max(p80, 5)`` changes: a repo-relative top quintile, but
never fewer than five commits. Two to four edits are what any function under
active work collects, and on a thin window (a shallow clone, whose blame
credits every older line to its boundary commit, or a young repository) the
p80 is 1 or 2, so the quintile alone would flag a function changed twice.

Severity — combined evidence, relative to that bar:

* MEDIUM   when the function is at-or-above the bar AND meets the
  structural floor (``ccn >= 10`` or ``max_nesting >= 3``).
* HIGH     when *both* axes are top-decile (mod_count >= 2 * bar OR ccn >= 15).
* CRITICAL when both axes are top-5% (mod_count >= 3 * bar AND ccn >= 20).

The relative cut-offs are a calibrated approximation of the Z-score
criterion from the spec — easier to reason about, no per-repo
distribution math, and they collapse to the same result on the synthetic
fixtures we test against.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from ..models import Severity
from .base import BiomarkerResult, FileContext

_CCN_FLOOR = 10
_MIN_CHANGES = 5
_NESTING_FLOOR = 3
_CCN_HIGH = 15
_CCN_CRITICAL = 20


def meets_structural_floor(fc) -> bool:
    return fc.ccn >= _CCN_FLOOR or fc.max_nesting >= _NESTING_FLOOR


def can_be_hotspot(changes: int, fc) -> bool:
    """Whether some bar makes a function with this many *changes* a hotspot."""
    return changes >= _MIN_CHANGES and meets_structural_floor(fc)


@dataclass
class HotspotCandidate:
    """One function that is a hotspot once the bar is at or under its changes."""

    changes: int
    function_name: str
    line_start: int
    line_end: int
    ccn: int
    max_nesting: int
    #: What the engine stamps on a finding inside the function.
    details: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def of(cls, fc, changes: int) -> HotspotCandidate:
        return cls(changes, fc.name, fc.start_line, fc.end_line, fc.ccn, fc.max_nesting)


def claim_function(functions: Iterable, name: str | None, line: int | None, claimed: set[int]):
    """The function a stored row names, the nearest start telling same-named ones apart.

    *claimed* holds start lines already matched, so each function is matched once.
    """
    named = [fc for fc in functions if fc.name == name and fc.start_line not in claimed]
    if not named:
        return None
    fc = min(named, key=lambda f: abs(f.start_line - (line or 0)))
    claimed.add(fc.start_line)
    return fc


def refresh_replayed(
    replayed: BiomarkerResult, functions, claimed: set[int] | None = None
) -> bool:
    """Bring a replayed hotspot's complexity up to date; False if it no longer qualifies.

    A re-score with no blame index replays the stored row, whose complexity
    figures an older walker wrote. Churn cannot be re-measured there, but
    complexity can, so a function that no longer clears the floor is dropped.
    *claimed* is as in :func:`claim_function`.
    """
    claimed = set() if claimed is None else claimed
    fc = claim_function(functions, replayed.function_name, replayed.line_start, claimed)
    if fc is None or not meets_structural_floor(fc):
        return False
    replayed.line_start, replayed.line_end = fc.start_line, fc.end_line
    replayed.details = {**replayed.details, "ccn": fc.ccn, "max_nesting": fc.max_nesting}
    mods, p80 = replayed.details.get("modification_count"), replayed.details.get("repo_p80")
    if isinstance(mods, int) and isinstance(p80, int):
        replayed.severity = _severity_for(mods, max(p80, _MIN_CHANGES), fc.ccn)
        replayed.reason = _reason(fc.name, mods, p80, fc)
    return True


def _reason(name: str, changes: int, p80: int, shape) -> str:
    return (
        f"{name} has been modified across at least {changes} commits (repo p80={p80}) "
        f"and carries CCN={shape.ccn} / nesting={shape.max_nesting}"
    )


def _severity_for(mod_count: int, bar: int, ccn: int) -> Severity:
    if mod_count >= 3 * bar and ccn >= _CCN_CRITICAL:
        return Severity.CRITICAL
    if mod_count >= 2 * bar or ccn >= _CCN_HIGH:
        return Severity.HIGH
    return Severity.MEDIUM


class FunctionHotspotDetector:
    name = "function_hotspot"
    category = "organizational"

    def detect(self, ctx: FileContext) -> list[BiomarkerResult]:
        p80 = ctx.repo_function_mod_p80
        if p80 is None or p80 <= 0:
            return []
        bar = max(p80, _MIN_CHANGES)
        return [
            BiomarkerResult(
                biomarker_type=self.name,
                severity=_severity_for(c.changes, bar, c.ccn),
                function_name=c.function_name,
                line_start=c.line_start,
                line_end=c.line_end,
                details={
                    "modification_count": c.changes,
                    "repo_p80": p80,
                    "ccn": c.ccn,
                    "max_nesting": c.max_nesting,
                    **c.details,
                },
                reason=_reason(c.function_name, c.changes, p80, c),
            )
            for c in ctx.hotspot_candidates
            if c.changes >= bar
        ]


BIOMARKER = FunctionHotspotDetector()
