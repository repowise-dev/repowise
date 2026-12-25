"""Repo hygiene: import cycles and vendored code in the code tree.

Cycles are the stored import loops of production files
(``graph_node_membership``). One that runs between folders is listed, with the
link its Break Cycle plan would cut; those inside one folder are a count.
Vendored files are the stored origin ``vendored`` outside a directory the
index already skips as vendor code. Here the origin is the finding, so it is
the one section that lists code that is not production.
"""

from __future__ import annotations

import json
from typing import Any

from repowise.core.analysis.actions.model import fingerprint
from repowise.core.fs_walk import POLICY_BLOCKED_DIRS

from ..context import FirstLookContext
from ..model import (
    Collected,
    FirstLookSection,
    Item,
    Location,
    PromptRef,
    file_link,
    first_look_sections,
    item_id,
    locations,
)

SECTION = "hygiene"


async def _cycles(ctx: FirstLookContext) -> tuple[list[Item], int]:
    """The loops between folders, and how many stay inside one."""
    from repowise.core.ingestion.cycles import between_folders
    from repowise.core.persistence.crud.graph import get_scc_members

    sccs = [
        members
        for members in (await get_scc_members(ctx.session, ctx.repository_id)).values()
        if all(ctx.is_production(m) for m in members)
    ]
    crossing = [members for members in sccs if between_folders(members)]
    cuts = await _cuts(ctx) if crossing else {}
    return [_cycle(m, cuts.get(tuple(m), {})) for m in crossing], len(sccs) - len(crossing)


def _weight(files: int, cut: dict[str, Any]) -> float:
    """Ranks the loops: the one whose link imports the fewest names leads, then the largest.

    One name is the same work in any loop, and it opens more in a larger one.
    A link the plan lists no names for follows, and a loop no single link opens is last.
    """
    names = len(cut.get("imports_only") or ()) or cut.get("imports_names") or 900
    return min(files, 999) + (1_000 - min(names, 900) if cut else 0) * 1_000.0


async def _cuts(ctx: FirstLookContext) -> dict[tuple[str, ...], dict[str, Any]]:
    """What to cut in each loop that one link opens, as item facts, by the loop's files."""
    from repowise.core.persistence.crud.analysis.refactoring import get_refactoring_suggestions

    rows = await get_refactoring_suggestions(
        ctx.session, ctx.repository_id, refactoring_type="break_cycle", include_unverified=True
    )
    plans = [json.loads(row.plan_json or "{}") for row in rows]
    return {
        tuple(plan.get("cycle") or ()): _cut_facts(plan)
        for plan in plans
        if len(plan.get("cut_edges") or ()) == 1
    }


def _cut_facts(plan: dict[str, Any]) -> dict[str, Any]:
    """Flat, since the item's prompt lists each fact on a line of its own."""
    (cut,) = plan["cut_edges"]
    facts = {
        "cut_in": cut["from"],
        "cut_import_of": cut["to"],
        "imports_only": cut.get("names"),
        "imports_names": cut.get("name_count"),
    }
    equal = plan.get("equal_cuts") or ()
    if len(equal) == 1:
        facts |= {"or_cut_in": equal[0]["from"], "or_cut_import_of": equal[0]["to"]}
    elif equal:
        facts["other_cuts_as_light"] = True
    return {k: v for k, v in facts.items() if v}


def _cycle(members: list[str], cut: dict[str, Any]) -> Item:
    # The file to edit leads, so the item opens where the work is.
    lead = cut.get("cut_in") or members[0]
    locs, total = locations([Location(m) for m in sorted(members, key=lambda m: m != lead)])
    return Item(
        id=item_id(SECTION, "import_cycle", members[0], ",".join(members)),
        section=SECTION,
        rule="import_cycle",
        title_facts={"files": total, **cut},
        locations=locs,
        locations_total=total,
        confidence="high",
        basis="inferred",
        severity="plan",
        effort="M",
        link=file_link(lead),
        prompt=PromptRef("first_look_item"),
        fingerprint=fingerprint(*members),
        origin="production",
        weight=_weight(total, cut),
    )


def _vendored(ctx: FirstLookContext) -> list[Item]:
    found = sorted(
        path
        for path, origin in ctx.origins.items()
        if origin == "vendored" and not POLICY_BLOCKED_DIRS.intersection(path.split("/")[:-1])
    )
    if not found:
        return []
    locs, total = locations([Location(p) for p in found])
    return [
        Item(
            id=item_id(SECTION, "vendored_in_tree", ""),
            section=SECTION,
            rule="vendored_in_tree",
            title_facts={"files": total},
            locations=locs,
            locations_total=total,
            confidence="high",
            basis="inferred",
            severity="plan",
            effort="S",
            link=file_link(found[0]),
            prompt=PromptRef("first_look_item"),
            fingerprint=fingerprint(*found),
            origin="vendored",
        )
    ]


async def collect(ctx: FirstLookContext) -> Collected:
    cycles, inside = await _cycles(ctx)
    return Collected(
        tuple(cycles + _vendored(ctx)), {"cycles_inside_folder": inside} if inside else {}
    )


first_look_sections.register(SECTION, FirstLookSection(SECTION, collect))
