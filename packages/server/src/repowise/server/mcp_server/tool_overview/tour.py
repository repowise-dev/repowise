"""Onboarding walks: the reading order and the topology-ordered guided tour."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from repowise.core.generation.layers import is_adjacent_layer
from repowise.core.generation.onboarding.slots import (
    ONBOARDING_ORDER,
    PROMOTED_SLOTS,
)
from repowise.core.persistence.models import Page


async def _build_reading_order(session: Any, repository: Any) -> list[dict[str, Any]]:
    """Canonical onboarding spine — only slots that actually produced a page."""
    ro_result = await session.execute(
        select(Page).where(
            Page.repository_id == repository.id,
            Page.page_type.in_(["onboarding", *PROMOTED_SLOTS.keys()]),
        )
    )
    slot_to_page: dict[str, Page] = {}
    for p in ro_result.scalars().all():
        if p.page_type == "onboarding":
            slot = (p.target_path or "").rsplit("/", 1)[-1]
        else:
            slot = PROMOTED_SLOTS.get(p.page_type, "")
        if slot and slot not in slot_to_page:
            slot_to_page[slot] = p
    reading_order: list[dict[str, Any]] = []
    for slot in ONBOARDING_ORDER:
        p = slot_to_page.get(slot)
        if p is None:
            continue
        reading_order.append(
            {
                "order": len(reading_order) + 1,
                "slot": slot,
                "title": p.title,
                "page_id": p.id,
                "target_path": p.target_path,
                # Where the page sits in the outline, whose order differs on purpose
                # from this onboarding curriculum.
                "section": p.section_number,
            }
        )
    return reading_order


def _dedupe_tour_steps(tour: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse a run of near-identical steps (same kind + reason) into one.

    Topology tours often emit a stretch of re-export-hub steps with an
    identical ``kind``/``reason`` ("The X layer's anchor…"); a fresh agent
    learns nothing from the second through Nth. Consecutive duplicates fold
    into the first; distinct steps and re-occurrences later in the walk survive.
    """
    deduped: list[dict[str, Any]] = []
    prev_key: tuple[Any, Any] | None = None
    for step in tour:
        key = (step.get("kind"), step.get("reason"))
        if key == prev_key:
            continue
        deduped.append(step)
        prev_key = key
    return deduped


def _build_guided_tour(
    overview_page: Page,
    result: dict[str, Any],
    sections: dict[str, str | None],
    want_tour: bool,
) -> None:
    """Attach the layer order always; the tour steps only behind include=["tour"]."""
    try:
        ov_meta = json.loads(overview_page.metadata_json or "{}")
    except (json.JSONDecodeError, TypeError):
        ov_meta = {}
    tour = _dedupe_tour_steps(ov_meta.get("guided_tour") or [])
    # The count names the steps include=["tour"] serves, after the fold above,
    # not the stored walk it was folded from.
    if tour and "tour_step_count" in result.get("architecture", {}):
        result["architecture"]["tour_step_count"] = len(tour)
    if want_tour and tour:
        result["guided_tour"] = [
            _tour_step(n, s, sections) for n, s in enumerate(tour, start=1)
        ]
        result["guided_tour_hint"] = (
            "Topology-ordered walk of the codebase: read these page_ids "
            "in order — entry points first, then the files they import, "
            "with infrastructure last. Each step builds on the previous."
        )
    # The KG layers already arrive in stack order under their current names;
    # the stored name list is only the fallback for an index without them.
    architecture = result.setdefault("architecture", {})
    # Filter on the stable id where the names pair with it one to one; a
    # model-given name ("Automated Test Suites") says nothing about the layer.
    names = ov_meta.get("layer_order") or []
    ids = ov_meta.get("layer_order_ids") or []
    keyed = zip(names, ids, strict=True) if len(ids) == len(names) else zip(names, names, strict=True)
    layer_order = [name for name, key in keyed if not is_adjacent_layer(key)]
    if layer_order and not architecture.get("layers"):
        architecture["layer_order"] = layer_order
    if not architecture:
        del result["architecture"]


def _tour_step(n: int, s: dict[str, Any], sections: dict[str, str | None]) -> dict[str, Any]:
    """One numbered tour stop, resolved to the page it lands on."""
    from repowise.core.generation.models import compute_page_id

    page_id = compute_page_id(s.get("page_type", "file_page"), s.get("target_path", ""))
    # A folder stop (where the tests live) has a page only when a module page
    # was written for that folder; never hand out an id that opens nothing.
    if s.get("page_type") == "module_page" and page_id not in sections:
        page_id = None
    return {
        "order": n,
        "title": s.get("title"),
        "kind": s.get("kind"),
        "reason": s.get("reason"),
        "target_path": s.get("target_path"),
        "page_id": page_id,
        # A tour crosses the outline rather than following it; the section
        # says where each stop landed.
        "section": sections.get(page_id),
    }
