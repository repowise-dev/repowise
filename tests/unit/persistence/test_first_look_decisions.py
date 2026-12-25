"""The report's Decisions section and Do next over a store with accepted decisions."""

from __future__ import annotations

import json

from repowise.core.persistence.models import DecisionRecord
from repowise.core.report.first_look.collect import collect_first_look
from repowise.core.report.first_look.text import item_text
from tests.unit.persistence.test_first_look_collect import NOW, _seed


async def test_decisions_name_their_changed_files_and_share_one_total(async_session) -> None:
    from repowise.core.persistence.crud.analysis.actions import load_repo_facts
    from repowise.core.persistence.crud.authority import count_decisions_by_lane
    from tests.unit.persistence.helpers import accept

    rid = await _seed(async_session)
    files = [f"src/gone{i}.py" for i in range(5)]
    for did, title, score in (("d1", "Use one queue", 1.0), ("d2", "Keep it small", 0.0)):
        record = DecisionRecord(id=did, repository_id=rid, title=title, decision=title,
                                rationale="It keeps one order.",
                                status="active", staleness_score=score,
                                affected_files_json=json.dumps(files))
        async_session.add(record)
        await async_session.flush()
        await accept(async_session, did)
        record.staleness_score = score
    await async_session.commit()

    lanes = await count_decisions_by_lane(async_session, rid)
    report = await collect_first_look(async_session, rid, now=NOW)
    section = report.section("decisions")
    facts = await load_repo_facts(async_session, rid)
    assert section.facts["accepted"] == facts.accepted_decisions == lanes["in_force"] == 2
    (item,) = section.items
    assert (item.title_facts["files"], item.title_facts["files_total"]) == (files[:3], 5)
    assert "`src/gone0.py`, `src/gone1.py`, `src/gone2.py` and 2 more" in item_text(item)
    assert facts.stale_decisions[0].changed_files == tuple(files)
