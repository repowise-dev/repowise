"""The living report: the first look as the index has it now, with each item's status.

:func:`build_living` collects the report at the index now (the one collect
:func:`.write.build_report` runs), compares it with the stored report (the
baseline, by item id as :func:`.staleness.compare` does) and reads each item's
status from the stores a mark writes to (:func:`.marks.item_statuses`). An
item the index no longer lists stays in place while a person's answer holds it
(done, acknowledged, a false positive, snoozed), and moves to the baseline's
``resolved`` list once nothing does, unless its rule only lists the head of a
ranking (``rank.RANKED_RULES``), which says nothing about a fix. An item the baseline never had is marked
``new``. Prose a model wrote for the baseline is kept for every item, section
and summary whose facts have not changed since.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .llm import describes_section, text_facts
from .marks import ItemStatus, item_statuses
from .model import FirstLookReport, Item, SectionBlock, section_cap
from .rank import RANKED_RULES, order_items, section_key, top_items
from .staleness import compare
from .text import WRITER, item_text, template_prose


@dataclass(frozen=True)
class LivingReport:
    #: The report now: current items plus answered items the index dropped.
    report: FirstLookReport
    statuses: Mapping[str, ItemStatus]
    #: Ids the baseline did not have.
    new: frozenset[str] = frozenset()
    #: Ids the baseline had with other facts (a moved fingerprint).
    changed: frozenset[str] = frozenset()
    #: Ids the index no longer finds that stay listed for a person's answer.
    carried: frozenset[str] = frozenset()
    #: The stored report this one is compared with; ``None`` when there is none.
    baseline: FirstLookReport | None = None
    #: Baseline items the index no longer finds and nobody answered.
    resolved: tuple[Item, ...] = ()
    #: Whether this call stored the baseline (there was none).
    wrote_baseline: bool = field(default=False, compare=False)

    def status(self, item_id: str) -> ItemStatus:
        return self.statuses.get(item_id) or ItemStatus()

    def change(self, item_id: str) -> str | None:
        """``new``, ``changed`` or ``resolved`` against the baseline; ``None`` when the same."""
        if item_id in self.new:
            return "new"
        if item_id in self.carried:
            return "resolved"
        return "changed" if item_id in self.changed else None

    def to_json(self) -> dict[str, Any]:
        data = self.report.to_json()
        for section in data["sections"]:
            for item in section["items"]:
                item.update(self.status(item["id"]).to_json())
                item["change"] = self.change(item["id"])
        if _model_written(self.baseline):
            # The model's wording dates from the baseline, not from this read.
            data["prose_source"]["written_at"] = self.baseline.stamp.created_at
        texts = _texts(self.baseline) if self.baseline is not None else {}
        resolved_reason = _resolved_reason(self.baseline, self.report)
        data["baseline"] = {
            "stamp": self.baseline.stamp.to_json() if self.baseline is not None else None,
            "resolved": [
                {
                    **i.to_json(),
                    **ItemStatus("resolved", reason=resolved_reason).to_json(),
                    "change": "resolved",
                    "text": texts.get(i.id) or item_text(i),
                }
                for i in self.resolved
            ],
        }
        return data


RECLASSIFIED_REASON = "reclassified by the analysis (no code change)"
CODE_CHANGED_REASON = "no longer found after code changed"


def _same_commit(baseline: FirstLookReport | None, current: FirstLookReport) -> bool:
    before = baseline.stamp.commit if baseline is not None else ""
    after = current.stamp.commit
    return bool(before and after and before == after)


def _resolved_reason(baseline: FirstLookReport | None, current: FirstLookReport) -> str | None:
    if _same_commit(baseline, current):
        return RECLASSIFIED_REASON
    if baseline is not None and baseline.stamp.commit and current.stamp.commit:
        return CODE_CHANGED_REASON
    return None


def _texts(report: FirstLookReport) -> dict[str, str]:
    return dict((report.prose or {}).get("items") or {})


async def load_baseline(
    session: Any, repository_id: str, repo_root: Path | None
) -> FirstLookReport | None:
    """The stored report: the checkout's file, else the index row."""
    from .context import repository_scope
    from .store import load_report, read_report_file

    name = await repository_scope(session, repository_id, repo_root)
    stored = read_report_file(repo_root, name) if repo_root is not None else None
    return stored or await load_report(session, repository_id, repository=name)


def _with_items(current: FirstLookReport, carried: list[Item]) -> FirstLookReport:
    """*current* with *carried* back in their sections, ranked."""
    if not carried:
        return current
    blocks = {b.key: b for b in current.sections}
    for item in carried:
        block = blocks.get(item.section) or SectionBlock(item.section, ())
        blocks[item.section] = dataclasses.replace(block, items=(*block.items, item))
    return dataclasses.replace(
        current,
        sections=tuple(
            dataclasses.replace(b, items=order_items(b.items))
            for b in sorted(blocks.values(), key=lambda b: section_key(b.key))
        ),
    )


def _open_top(report: FirstLookReport, statuses: Mapping[str, ItemStatus]) -> tuple[str, ...]:
    """"Do these first" over the open items only."""
    open_blocks = [
        dataclasses.replace(
            b, items=tuple(i for i in b.items if statuses.get(i.id, ItemStatus()).status == "open")
        )
        for b in report.sections
    ]
    return top_items(open_blocks)


def _model_written(baseline: FirstLookReport | None) -> bool:
    return baseline is not None and (baseline.prose or {}).get("writer") not in (None, WRITER)


def _kept_sections(
    report: FirstLookReport, baseline: FirstLookReport, same: set[str]
) -> dict[str, str]:
    """The baseline's section intros whose sections hold the same unchanged items
    and counts."""
    was = (baseline.prose or {}).get("sections") or {}
    old = {b.key: ({i.id for i in b.items}, dict(b.facts)) for b in baseline.sections}
    out = {}
    for block in report.sections:
        ids = {i.id for i in block.items}
        # An intro that only describes its section is not kept, so the template's
        # conclusion replaces it.
        intro = was.get(block.key)
        unmoved = ids <= same and (ids, dict(block.facts)) == old.get(block.key)
        if intro and unmoved and not describes_section(intro):
            out[block.key] = intro
    return out


def _repo_facts(report: FirstLookReport) -> tuple[Any, ...]:
    """The repo-level and section facts a summary or headline may state.

    The items do not cover these, so a model's summary written at index time is
    kept only while the health score, its band, the file count, the headline
    facts and every section's counts are what it was written from; otherwise the
    template states the live ones.
    The raw score, not the printed one: a summary written before the model was
    kept off the score may have rounded it.
    """
    health = report.repo.get("health") or {}
    return (
        health.get("score"),
        health.get("band"),
        report.repo.get("files"),
        report.repo.get("headline_facts") or None,
        {b.key: dict(b.facts) for b in report.sections},
    )


def _prose(report: FirstLookReport, baseline: FirstLookReport | None) -> dict[str, Any]:
    """Template text, with a model's baseline text wherever its facts still hold."""
    prose = template_prose(report)
    if not _model_written(baseline):
        return prose
    was = baseline.prose
    # Not the fingerprint: it keys a person's answer, and a rule may key it on
    # less than its text states (a stale decision on its id alone).
    before = {i.id: text_facts(i) for i in baseline.items()}
    same = {i.id for i in report.items() if before.get(i.id) == text_facts(i)}
    # The model wrote only the items a page shows; the rest hold the template's
    # text of that release, so today's replaces it.
    written = {i.id for b in baseline.sections for i in b.items[: section_cap(b.key)]}
    items = _texts(baseline)
    prose["items"] = {
        k: (items[k] if k in same & written and items.get(k) else v)
        for k, v in prose["items"].items()
    }
    prose["sections"].update(_kept_sections(report, baseline, same))
    unchanged = set(before) == {i.id for i in report.items()} == same
    if unchanged and _repo_facts(baseline) == _repo_facts(report):
        prose.update({k: was[k] for k in ("summary", "headline") if was.get(k)})
    prose["writer"] = was["writer"]
    return prose


async def _current(
    session: Any,
    repository_id: str,
    root: Path | None,
    store_missing: bool,
    app_url: str | None,
    unavailable: Mapping[str, str] | None,
    cross_repo: Mapping[str, Any] | None,
) -> tuple[FirstLookReport, FirstLookReport | None, bool]:
    """The report at the index now, the stored one, and whether this call stored it."""
    from .write import build_report, write_first_look

    baseline = await load_baseline(session, repository_id, root)
    if baseline is None and store_missing:
        current = await write_first_look(
            session,
            repository_id,
            root,
            app_url=app_url,
            unavailable=unavailable,
            cross_repo=cross_repo,
        )
        return current, current, True
    report = await build_report(
        session, repository_id, root, unavailable=unavailable, cross_repo=cross_repo
    )
    return report, baseline, False


def _finish(
    current: FirstLookReport,
    baseline: FirstLookReport | None,
    carried: list[Item],
    statuses: Mapping[str, ItemStatus],
) -> FirstLookReport:
    """*current* with the answered items it dropped, open-only "Do these first",
    and the prose (a model's where it still holds, stamped as the model's)."""
    report = _with_items(current, carried)
    report = dataclasses.replace(report, top=_open_top(report, statuses))
    stamp = report.stamp
    if _model_written(baseline):
        stamp = dataclasses.replace(stamp, generator=baseline.stamp.generator, cost=baseline.stamp.cost)
    return dataclasses.replace(report, stamp=stamp, prose=_prose(report, baseline))


# Sections that list findings in every origin (``sections/security.py``,
# ``sections/docs.py``); the rest list production code only.
_EVERY_ORIGIN = frozenset({"security", "docs"})


async def _left_production(session: Any, repository_id: str, items: list[Item]) -> set[str]:
    """Ids of *items* the baseline listed for production files of which the index
    now reads one as another origin (a copied library, a test). Their sections
    list production code only, so such an item is left out, neither carried nor
    resolved."""
    from repowise.core.analysis.test_reach.db import stored_origins
    from repowise.core.code_origin import origins_of

    from .context import PRODUCTION

    listed = [
        i
        for i in items
        if i.origin == PRODUCTION and i.locations and i.section not in _EVERY_ORIGIN
    ]
    if not listed:
        return set()
    paths = list({loc.path for i in listed for loc in i.locations})
    origins = origins_of(paths, await stored_origins(session, repository_id, paths))
    return {i.id for i in listed if any(origins[loc.path] != PRODUCTION for loc in i.locations)}


async def build_living(
    session: Any,
    repository_id: str,
    repo_root: Path | str | None,
    *,
    store_missing: bool = False,
    app_url: str | None = None,
    unavailable: Mapping[str, str] | None = None,
    cross_repo: Mapping[str, Any] | None = None,
) -> LivingReport:
    """The report at the index now, against the stored one, with every item's status.

    With *store_missing* and no stored report, the report collected now is
    stored first (as ``init`` writes it, *app_url* in its rendered files) and
    is its own baseline. *unavailable* maps a section key to why this store
    holds no inputs for it (:func:`.collect.collect_first_look`): the section
    is listed as unavailable instead of collected, and a baseline's items in
    it are left out (neither carried nor resolved). *cross_repo* is
    :attr:`.context.FirstLookContext.cross_repo`.
    """
    root = Path(repo_root) if repo_root is not None else None
    current, baseline, wrote = await _current(
        session, repository_id, root, store_missing, app_url, unavailable, cross_repo
    )
    if baseline is None:
        statuses = await item_statuses(session, repository_id, current.items())
        report = _finish(current, None, [], statuses)
        return LivingReport(report=report, statuses=statuses)
    found = compare(baseline, current.items(), unknown=current.unavailable)
    now_ids = {i.id for i in current.items()}
    # A section the host never stored has no items now; its baseline items are left out.
    skipped = unavailable or {}
    dropped = [i for i in baseline.items() if i.id not in now_ids and i.section not in skipped]
    left = await _left_production(session, repository_id, dropped)
    dropped = [i for i in dropped if i.id not in left]
    # A section the index cannot read now keeps the baseline's items as they were.
    statuses = await item_statuses(
        session,
        repository_id,
        [*current.items(), *dropped],
        gone=[i.id for i in dropped if i.section not in found.unknown],
    )
    carried = [i for i in dropped if statuses[i.id].status != "resolved"]
    return LivingReport(
        report=_finish(current, baseline, carried, statuses),
        statuses=statuses,
        new=frozenset(i.id for i in found.new),
        changed=frozenset(found.changed),
        carried=frozenset(i.id for i in carried),
        baseline=baseline,
        resolved=tuple(
            i
            for i in dropped
            if statuses[i.id].status == "resolved" and i.rule not in RANKED_RULES
        ),
        wrote_baseline=wrote,
    )


__all__ = ["LivingReport", "build_living", "load_baseline"]
