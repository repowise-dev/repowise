"""Dead code by confidence tier, with the findings gated languages hold back.

Counts come from the stored summary every dead-code surface serves, with the
workspace's cross-repo cut when the context carries one; the stored
``safe_to_delete`` flag is never read. Findings are candidates for a person
to confirm, not a removal list, so the headline says so and names the files
holding the strongest ones (:data:`TOP_FILES`). Production code in a language no pass
judges is named as unresolved, and a repository whose production code is all
in such languages gets no count at all: a zero there would read as a pass.
"""

from __future__ import annotations

from typing import Any

from repowise.core.report.model import ReportContext, Section, check, report_sections

_METHOD = "static reachability findings, open status, tiered by confidence"
#: Files the headline names, strongest candidates first.
TOP_FILES = 10


async def collect(ctx: ReportContext) -> list[dict[str, Any]]:
    from repowise.core.analysis.dead_code.serving import (
        NEED_A_LOOK_COMMAND,
        TIER_DESCRIPTIONS,
        need_a_look_text,
    )
    from repowise.core.components.store import dead_code_ran
    from repowise.core.persistence.crud.analysis.dead_code import get_dead_code_summary

    if not await dead_code_ran(ctx.session, ctx.repository_id):
        return [
            check(
                "dead-code",
                reason="dead-code analysis has not run for this repository",
                method=_METHOD,
                basis="unresolved",
            )
        ]
    summary = await get_dead_code_summary(
        ctx.session, ctx.repository_id, top=TOP_FILES, **(ctx.cross_repo or {})
    )
    # Only with no finding: a pass the coverage sentence does not name (single-file
    # components) can still have found something.
    found = summary["total_findings"] + summary["need_a_look"]
    if summary["not_judged"] and not summary["judged_languages"] and not found:
        return [_unjudged(summary["not_judged"])]
    tiers = summary["confidence_summary"]
    more = need_a_look_text(summary["need_a_look"], NEED_A_LOOK_COMMAND)
    out = [
        check(
            "dead-code",
            reason=(
                f"{summary['total_findings']} dead-code candidate(s) to confirm before removal, "
                f"{summary['total_lines']} line(s) where counted"
            ),
            details=[
                *_top_file_details(summary),
                *([more] if more else []),
                *(f"{kind}: {n}" for kind, n in sorted(summary["by_kind"].items())),
                *_coverage_details(summary),
            ],
            method=_METHOD,
            basis="inferred",
            data={
                "by_kind": summary["by_kind"],
                "need_a_look": summary["need_a_look"],
                "lines": summary["total_lines"],
                "top_files": summary["top_files"],
            },
        )
    ]
    if summary["not_judged"]:
        out.append(_unjudged(summary["not_judged"], name="dead-code:not-judged"))
    for tier in ("high", "medium", "low"):
        out.append(
            check(
                f"dead-code:{tier}",
                reason=f"{tiers[tier]} candidate(s) at {tier} confidence",
                details=[TIER_DESCRIPTIONS[tier]],
                method=_METHOD,
                basis="inferred",
                data={"count": tiers[tier]},
            )
        )
    for language, held in sorted(summary["gated"].items()):
        out.append(
            check(
                f"dead-code:gated:{language}",
                reason=f"{held['count']} finding(s) held back: {held['reason']}",
                method=_METHOD,
                basis="gated",
                data={"count": held["count"]},
            )
        )
    return out


def _top_file_details(summary: dict[str, Any]) -> list[str]:
    """One line per file holding the strongest candidates, with its confidence."""
    top = summary["top_files"]
    lines = [
        f"{t['file_path']}: {t['tier']} confidence ({t['confidence']:.2f}), {_what(t)}, "
        f"{t['lines']} line(s)"
        for t in top
    ]
    if top:
        lines.insert(0, f"strongest candidates, {len(top)} file(s) by confidence:")
    return lines


def _what(top: dict[str, Any]) -> str:
    if top["whole"] == "file":
        return "unreachable file"
    if top["whole"] == "package":
        return "unused package"
    return f"{top['findings']} unused symbol(s)"


def _coverage_details(summary: dict[str, Any]) -> list[str]:
    """The coverage line over the judged languages: which kinds no pass judges."""
    from repowise.core.analysis.dead_code.serving import coverage_line

    judged = dict.fromkeys(summary["judged_languages"], 0)
    line = coverage_line(judged, private_listed=False, private_opt_in=None)
    return [line] if line else []


def _unjudged(not_judged: dict[str, int], *, name: str = "dead-code") -> dict[str, Any]:
    """An unresolved item for production code no dead-code pass judges."""
    from repowise.core.analysis.dead_code.serving import not_judged_text

    return check(
        name,
        reason=f"not judged for {not_judged_text(not_judged)}",
        method="the language registry's dead-code exemptions, over the production files",
        basis="unresolved",
        data={"not_judged": not_judged},
    )


report_sections.register(
    "dead-code",
    Section(
        title="Dead code",
        summary="Unreachable files and unused exports by confidence tier.",
        collect=collect,
        order=40,
    ),
)
