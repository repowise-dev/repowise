"""An item's agent prompt, rendered on demand by the renderer it names.

Every prompt comes from ``core/agent_prompts``: an action through
``render_action``, a Fix-first item through ``render_fix_item``, a
performance cause through ``render_perf_opportunity`` and anything else
through ``render_first_look_item``. The payload is read again by its id, so a
prompt says what the index holds now. A secret's prompt never carries its
value: the ``live_secret`` action holds its location and kind only.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from repowise.core.agent_prompts import (
    render_action,
    render_first_look_item,
    render_first_look_report,
    render_fix_item,
    render_perf_opportunity,
)

from .model import FirstLookReport, Item, section_cap
from .rank import STANDING_RULES
from .text import item_text


def perf_detail(row: Any) -> dict[str, Any]:
    """What ``render_perf_opportunity`` reads, from a stored opportunity row."""
    from repowise.core.analysis.health.biomarker_labels import biomarker_label
    from repowise.core.analysis.health.rows import detail_map
    from repowise.core.analysis.health.worth import (
        execution_role,
        first_call_site,
        measured,
        perf_facets,
    )

    from .sections._common import confidence, effort, short_symbol

    details = detail_map(row)
    plan = details.get("plan") or {}
    steps = [
        {
            "order": s.get("order") or n,
            "action": s.get("action") or "",
            "file_path": s.get("file_path"),
            "line": s.get("line"),
        }
        for n, s in enumerate(plan.get("steps") or (), 1)
        if s.get("action")
    ]
    facets = perf_facets(row)
    # A call site's line belongs to its own file: the heading names the cause's
    # file, so it carries a line only when the first call site is there too.
    site = first_call_site(row)
    return {
        "opportunity_id": row.opportunity_id,
        "file_path": row.file_path,
        "symbol": short_symbol(row.intervention_symbol),
        "line": site["line"] if site and site["file_path"] == row.file_path else None,
        "marker_label": biomarker_label(row.biomarker_type),
        "rationale": details.get("fix_rationale") or "",
        "steps": steps,
        "effort": effort(plan.get("effort_bucket")),
        "confidence": confidence(facets.get("actionability_confidence")),
        "measured": measured(facets),
        "role": execution_role(row),
        "prerequisite": (plan.get("validation") or {}).get("prerequisite"),
    }


async def _item_renderer(
    session: Any,
    repository_id: str,
    item: Item,
    repo_name: str | None,
    setup: Any | None,
    actions: Mapping[str, Any] | None,
) -> Callable[[str], str]:
    """Render *item*'s prompt for a flavor, its payload read from the store once."""
    ref = item.prompt
    if ref.renderer == "action" and ref.payload_ref:
        from repowise.core.persistence.crud.analysis.actions import load_action

        action = (
            actions.get(ref.payload_ref)
            if actions is not None
            else await load_action(session, repository_id, ref.payload_ref, setup=setup)
        )
        if action is not None:
            return lambda flavor: render_action(action.as_dict(), flavor, repo_name)
    elif ref.renderer == "fix_item" and ref.payload_ref:
        from repowise.core.persistence.crud.analysis.fix_first import load_fix_first

        queue = await load_fix_first(session, repository_id, limit=None, item_id=ref.payload_ref)
        if queue.items:
            fix = queue.items[0]
            return lambda flavor: render_fix_item(fix.as_dict(), flavor, repo_name)
    elif ref.renderer == "perf_opportunity" and ref.payload_ref:
        from repowise.core.persistence.crud.analysis.performance import (
            get_performance_opportunity,
        )

        row = await get_performance_opportunity(session, repository_id, ref.payload_ref)
        if row is not None and row.status == "open":
            return lambda flavor: render_perf_opportunity(perf_detail(row), flavor, repo_name)
    return lambda flavor: render_first_look_item(item.to_json(), flavor, repo_name)


async def render_item_prompts(
    session: Any,
    repository_id: str,
    item: Item,
    *,
    flavors: Sequence[str],
    repo_name: str | None = None,
    setup: Any | None = None,
    actions: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """*item*'s prompt for each of *flavors*, its payload read once: see
    :func:`render_item_prompt`."""
    render = await _item_renderer(session, repository_id, item, repo_name, setup, actions)
    return {flavor: render(flavor) for flavor in flavors}


async def render_item_prompt(
    session: Any,
    repository_id: str,
    item: Item,
    *,
    flavor: str = "generic",
    repo_name: str | None = None,
    setup: Any | None = None,
    actions: Mapping[str, Any] | None = None,
) -> str:
    """The "Fix with your agent" prompt for *item*, from what the index holds now.

    An item whose source no longer exists (the action stopped firing, the
    cause was fixed) gets the generic item prompt from the report's own facts.
    *actions* is :func:`~repowise.core.analysis.actions.engine.actions_by_id`
    when the caller renders many prompts, so the facts are read once.
    """
    render = await _item_renderer(session, repository_id, item, repo_name, setup, actions)
    return render(flavor)


def _open_task(item: Item, statuses: Mapping[str, str], standing: bool) -> bool:
    """Open, and (unless *standing*) a job someone can finish: a standing
    condition (one person holds the code) is none."""
    return statuses.get(item.id, "open") == "open" and (standing or item.rule not in STANDING_RULES)


def _one_line(item: Item, prose: Mapping[str, Any]) -> str:
    text = prose.get(item.id)
    return " ".join((text if isinstance(text, str) and text else item_text(item)).split())


def render_report_prompt(
    report: FirstLookReport,
    *,
    flavor: str = "generic",
    repo_name: str | None = None,
    per_section: int | None = None,
    statuses: Mapping[str, str] | None = None,
    standing: bool = False,
) -> str:
    """The "Work through this report" prompt: the open items a page shows, in
    report order (*per_section* each, else :func:`.model.section_cap`), each
    with its one-line text, and how many open items the caps left out.
    *statuses* is each item's status (:mod:`.marks`); an item with none reads
    as open. Standing conditions (:data:`.rank.STANDING_RULES`) stay out
    unless *standing*: one section's prompt asked for by name keeps them."""
    statuses = statuses or {}
    prose = (report.prose or {}).get("items") or {}
    open_items = [
        (s.key, [i for i in s.items if _open_task(i, statuses, standing)]) for s in report.sections
    ]
    items: list[Mapping[str, Any]] = [
        {**i.to_json(), "text": _one_line(i, prose)}
        for key, listed in open_items
        for i in listed[: per_section or section_cap(key)]
    ]
    return render_first_look_report(
        items,
        flavor,
        repo_name or report.repo.get("name"),
        total=sum(len(listed) for _, listed in open_items),
    )


__all__ = ["perf_detail", "render_item_prompt", "render_item_prompts", "render_report_prompt"]
