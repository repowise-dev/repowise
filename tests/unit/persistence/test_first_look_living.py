"""The living report over a real store: statuses from the mark stores, new and
resolved items against the stored report, and the exports that print it."""

from __future__ import annotations

import dataclasses
import json

import pytest
from sqlalchemy import delete, select, update

from repowise.core.analysis.health.grading import format_score
from repowise.core.persistence.crud.analysis.actions import get_action_states
from repowise.core.persistence.models import (
    DocDriftFinding,
    GitCommitFile,
    GitMetadata,
    HealthFileMetric,
    HealthFinding,
    PerformanceOpportunity,
)
from repowise.core.report.first_look.living import build_living
from repowise.core.report.first_look.llm import text_facts
from repowise.core.report.first_look.marks import mark_item
from repowise.core.report.first_look.render import render_first_look_markdown
from repowise.core.report.first_look.store import read_report_file, write_report_file
from repowise.core.report.first_look.write import render_document
from tests.unit.persistence.test_first_look_collect import SECRET, _do_next, _seed, seed_hotspots


def _items(data: dict) -> dict[str, dict]:
    return {i["id"]: i for s in data["sections"] for i in s["items"]}


def _rule(data: dict, rule: str) -> dict:
    return next(i for i in _items(data).values() if i["rule"] == rule)


async def test_with_no_stored_report_it_writes_one_and_reads_all_open(async_session, tmp_path) -> None:
    rid = await _seed(async_session)
    living = await build_living(async_session, rid, tmp_path, store_missing=True)

    assert living.wrote_baseline and read_report_file(tmp_path) is not None
    data = living.to_json()
    assert {i["status"] for i in _items(data).values()} == {"open"}
    assert {i["change"] for i in _items(data).values()} == {None}
    assert data["baseline"] == {"stamp": living.baseline.stamp.to_json(), "resolved": []}
    for item in _items(data).values():
        assert {"status_reason", "status_until"} <= set(item)


async def test_statuses_new_and_resolved_against_the_stored_report(async_session, tmp_path) -> None:
    rid = await _seed(async_session)
    first = (await build_living(async_session, rid, tmp_path, store_missing=True)).to_json()
    secret, exports = _rule(first, "hardcoded_password"), _rule(first, "safe_to_delete")
    perf = _rule(first, "io_in_loop")

    await mark_item(async_session, rid, secret["id"], "done")
    await mark_item(async_session, rid, exports["id"], "ack", reason="plugin API")
    async_session.add(
        DocDriftFinding(repository_id=rid, file_path="docs/other.md", kind="path", line_number=2,
                        target="src/old.py", raw="src/old.py", confidence=0.9)
    )
    await async_session.execute(
        delete(PerformanceOpportunity).where(PerformanceOpportunity.opportunity_id == "perf1")
    )
    await async_session.commit()

    living = await build_living(async_session, rid, tmp_path)
    data = living.to_json()
    items = _items(data)
    assert not living.wrote_baseline
    assert items[secret["id"]]["status"] == "done"
    # The answered rows left the collector's open set; the item stays, answered.
    assert (items[exports["id"]]["status"], items[exports["id"]]["status_reason"]) == (
        "acknowledged",
        "plugin API",
    )
    # The index no longer finds it; it stays listed for the answer.
    assert items[exports["id"]]["change"] == "resolved"
    new = [i for i in items.values() if i["change"] == "new"]
    assert [i["locations"][0]["path"] for i in new] == ["docs/other.md"]
    (resolved,) = data["baseline"]["resolved"]
    assert resolved["id"] == perf["id"] and resolved["status"] == "resolved"
    assert resolved["change"] == "resolved"
    assert resolved["text"] == first["prose"]["items"][perf["id"]]
    assert perf["id"] not in items
    # "Do these first" and the whole-report prompt take open items only.
    assert secret["id"] not in data["top"] and exports["id"] not in data["top"]
    doc = await render_document(async_session, rid, living, prompts=False)
    assert "prompts" not in doc
    assert secret["id"] not in doc["report_prompt"] and new[0]["id"] in doc["report_prompt"]
    assert "repowise mark <id> done" in doc["report_prompt"]

    md = render_first_look_markdown(doc)
    assert "<details>" not in md
    assert "acknowledged: plugin API" in md and "  done · " in md
    assert "## Resolved since the first look" in md
    assert "1 resolved, 1 done, 1 acknowledged, 1 new." in md
    assert SECRET not in md


async def test_an_answer_moves_the_lead_with_do_next(async_session, tmp_path) -> None:
    rid = await _seed(async_session)
    await seed_hotspots(async_session, rid)
    first = (await build_living(async_session, rid, tmp_path, store_missing=True)).to_json()
    lead = _items(first)[first["top"][0]]
    assert lead["locations"][0]["path"] == "src/hot.py"
    await mark_item(async_session, rid, lead["id"], "done")

    after = (await build_living(async_session, rid, tmp_path)).to_json()
    # The answered row keeps its place in the section; the next one leads both.
    assert _items(after)[lead["id"]]["status"] == "done"
    now_first = _items(after)[after["top"][0]]
    do_next = (await _do_next(async_session, rid))[0]
    assert now_first["locations"][0]["path"] == do_next["target"]["path"] == "src/warm.py"


async def test_a_row_another_overtakes_is_not_resolved(async_session, tmp_path) -> None:
    from repowise.core.report.first_look.staleness import staleness

    rid = await _seed(async_session)
    await seed_hotspots(async_session, rid)
    first = await build_living(async_session, rid, tmp_path, store_missing=True)
    # Out of the ranking, with nothing said about why.
    await async_session.execute(
        update(GitMetadata).where(GitMetadata.file_path == "src/warm.py").values(bug_magnet=False)
    )
    await async_session.commit()
    after = await build_living(async_session, rid, tmp_path)
    assert "src/warm.py" not in {i.locations[0].path for i in after.report.items() if i.rule == "fragile_file"}
    assert after.resolved == ()
    assert (await staleness(async_session, rid, first.report)).fixed == ()


async def test_a_models_text_is_kept_where_its_facts_still_hold(async_session, tmp_path) -> None:
    rid = await _seed(async_session)
    first = await build_living(async_session, rid, tmp_path, store_missing=True)
    report = first.baseline
    prose = {
        **report.prose,
        "writer": "model-x",
        "items": {i.id: f"Model text for {i.rule}." for i in report.items()},
        "summary": "Model summary.",
    }
    stamp = dataclasses.replace(report.stamp, generator="model-x", cost=0.003)
    write_report_file(tmp_path, dataclasses.replace(report, prose=prose, stamp=stamp))
    async_session.add_all(
        [
            DocDriftFinding(repository_id=rid, file_path="docs/guide.md", kind="path",
                            line_number=9, target="src/gone.py", raw="src/gone.py", confidence=0.9),
            GitCommitFile(repository_id=rid, sha="old", file_path="src/gone.py"),
        ]
    )
    await async_session.commit()

    living = await build_living(async_session, rid, tmp_path)
    texts = living.report.prose["items"]
    docs = next(i for i in living.report.items() if i.section == "docs")
    secret = next(i for i in living.report.items() if i.section == "security")
    assert texts[secret.id] == "Model text for hardcoded_password."
    assert texts[docs.id] != "Model text for broken_doc_refs."  # its facts changed
    assert living.report.prose["summary"] != "Model summary."  # the report changed
    assert living.report.stamp.generator == "model-x"
    data = living.to_json()
    assert _items(data)[docs.id]["change"] == "changed"
    assert data["prose_source"] == {
        "writer": "model-x", "written_at": report.stamp.created_at, "cost_usd": 0.003,
    }


async def test_text_kept_from_fewer_facts_gives_way_without_a_rewrite(async_session, tmp_path) -> None:
    """An older release stored fewer facts under the same fingerprint: the reader
    gets the text built from today's facts, and the rest of the model's stays."""
    rid = await _seed(async_session)
    report = (await build_living(async_session, rid, tmp_path, store_missing=True)).baseline
    built = report.prose
    secret = next(i for i in report.items() if i.section == "security")
    older = next(
        i for i in report.items() if i.section != "security" and len(i.title_facts) > 1
    )

    def stored(block):
        items = tuple(
            dataclasses.replace(i, title_facts=dict(list(i.title_facts.items())[:1]))
            if i.id == older.id
            else i
            for i in block.items
        )
        return dataclasses.replace(block, items=items)

    prose = {
        **built,
        "writer": "model-x",
        "summary": "Model summary.",
        "items": {i.id: "Model text." for i in report.items()},
        "sections": {b.key: "Every one of these needs a look today." for b in report.sections},
    }
    sections = tuple(stored(b) for b in report.sections)
    write_report_file(tmp_path, dataclasses.replace(report, prose=prose, sections=sections))

    living = await build_living(async_session, rid, tmp_path)
    now = living.report.prose
    assert living.changed == frozenset()  # same fingerprints: nothing else says so
    assert now["items"][older.id] == built["items"][older.id]
    assert now["items"][secret.id] == "Model text."
    assert now["sections"][older.section] == built["sections"][older.section]
    assert now["sections"]["security"] == "Every one of these needs a look today."
    assert now["summary"] == built["summary"]


async def test_an_intro_and_the_summary_go_when_a_sections_counts_moved(async_session, tmp_path) -> None:
    rid = await _seed(async_session)
    report = (await build_living(async_session, rid, tmp_path, store_missing=True)).baseline
    block = report.sections[0]
    intro = "Every one of these needs a look today."
    prose = {
        **report.prose, "writer": "model-x", "sections": {block.key: intro}, "summary": "Model summary.",
    }
    for facts, kept in ((block.facts, True), ({**block.facts, "accepted": 999}, False)):
        sections = (dataclasses.replace(block, facts=facts), *report.sections[1:])
        write_report_file(tmp_path, dataclasses.replace(report, prose=prose, sections=sections))
        now = (await build_living(async_session, rid, tmp_path)).report.prose
        assert (now["sections"][block.key] == intro) is kept
        assert (now["summary"] == "Model summary.") is kept


async def test_facts_that_differ_only_in_a_folder_are_different_facts(async_session, tmp_path) -> None:
    rid = await _seed(async_session)
    item = (await build_living(async_session, rid, tmp_path)).report.items()[0]
    one, two = (
        dataclasses.replace(item, title_facts={"files": [path]}) for path in ("a/git.py", "b/git.py")
    )
    assert text_facts(one) != text_facts(two)


async def test_text_the_model_never_wrote_is_built_again(async_session, tmp_path, monkeypatch) -> None:
    """Past the shown items a stored report holds the template's text of its release."""
    rid = await _seed(async_session)
    report = (await build_living(async_session, rid, tmp_path, store_missing=True)).baseline
    prose = {
        **report.prose, "writer": "model-x", "items": {i.id: "Old wording." for i in report.items()},
    }
    write_report_file(tmp_path, dataclasses.replace(report, prose=prose))
    monkeypatch.setattr("repowise.core.report.first_look.living.section_cap", lambda _key: 0, raising=False)
    now = (await build_living(async_session, rid, tmp_path)).report.prose["items"]
    assert now == report.prose["items"]


async def test_a_models_summary_goes_when_the_health_figure_moved(async_session, tmp_path) -> None:
    """Item fingerprints miss the repo score, so the summary is checked against it."""
    rid = await _seed(async_session)
    report = (await build_living(async_session, rid, tmp_path, store_missing=True)).baseline
    live = report.repo["health"]["score"]
    prose = {**report.prose, "writer": "model-x", "summary": "Model summary."}

    def store(score: float) -> None:
        repo = {**report.repo, "health": {**report.repo["health"], "score": score}}
        write_report_file(tmp_path, dataclasses.replace(report, repo=repo, prose=prose))

    # Written from the live score: the model's summary still holds.
    store(live)
    assert (await build_living(async_session, rid, tmp_path)).report.prose["summary"] == "Model summary."
    # Written when the score was 0.01 higher (a summary may have rounded it): the live figure.
    store(live + 0.01)
    summary = (await build_living(async_session, rid, tmp_path)).report.prose["summary"]
    assert summary != "Model summary."
    assert f"Health is {format_score(live)} out of 10" in summary
    # Same figure, but the headline's measured facts moved: the template's text again.
    moved = {**report.repo, "headline_facts": [{"id": "defect_accuracy", "hits": 99, "k": 99}]}
    write_report_file(tmp_path, dataclasses.replace(report, repo=moved, prose=prose))
    assert (await build_living(async_session, rid, tmp_path)).report.prose["summary"] != "Model summary."


async def test_an_item_whose_file_left_production_is_neither_carried_nor_resolved(
    async_session, tmp_path
) -> None:
    """A file the index now reads as a copied library takes its baseline items with it,
    though their rows are still open: the sections list production code only."""
    rid = await _seed(async_session)
    first = (await build_living(async_session, rid, tmp_path, store_missing=True)).to_json()
    perf = _rule(first, "io_in_loop")
    assert perf["locations"][0]["path"] == "src/repo.py"
    await async_session.execute(
        update(HealthFileMetric)
        .where(HealthFileMetric.repository_id == rid, HealthFileMetric.file_path == "src/repo.py")
        .values(code_origin="vendored")
    )
    await async_session.commit()

    data = (await build_living(async_session, rid, tmp_path)).to_json()
    assert perf["id"] not in _items(data)
    assert perf["id"] not in {i["id"] for i in data["baseline"]["resolved"]}


async def test_a_cycle_leaves_when_any_member_left_production_but_security_stays(
    async_session, tmp_path
) -> None:
    rid = await _seed(async_session)
    first = (await build_living(async_session, rid, tmp_path, store_missing=True)).to_json()
    cycle, secret = _rule(first, "import_cycle"), _rule(first, "hardcoded_password")
    await mark_item(async_session, rid, secret["id"], "done")
    await async_session.execute(
        update(HealthFileMetric)
        .where(
            HealthFileMetric.repository_id == rid,
            HealthFileMetric.file_path.in_(["ui/b.ts", "src/settings.py"]),
        )
        .values(code_origin="vendored")
    )
    await async_session.commit()

    data = (await build_living(async_session, rid, tmp_path)).to_json()
    assert cycle["id"] not in _items(data)
    assert cycle["id"] not in {i["id"] for i in data["baseline"]["resolved"]}
    # Security lists every origin, so the answered secret is still read.
    assert _items(data)[secret["id"]]["status"] == "done"


def _dispatch_finding(rid: str, marker: str, public_id: str, **fields) -> HealthFinding:
    values = {
        "severity": "high", "function_name": "App.dispatch", "health_impact": 1.5,
        "line_start": 10, "line_end": 120,
        "details_json": json.dumps({"ccn": 40, "nloc": 94, "max_nesting": 4,
                                    "deepest_block": {"start": 20, "end": 60}}),
        **fields,
    }
    return HealthFinding(
        repository_id=rid, file_path="src/big.py", biomarker_type=marker, public_id=public_id, **values
    )


async def _seed_dispatch(session) -> str:
    """One function with three findings, the strongest leading its item, and an
    overload of the same name in the same file."""
    rid = await _seed(session)
    await seed_hotspots(session, rid)
    await session.execute(delete(HealthFinding).where(HealthFinding.file_path == "src/big.py"))
    session.add_all([
        _dispatch_finding(rid, "complex_method", "hf_ccn", health_impact=2.0),
        _dispatch_finding(rid, "nested_complexity", "hf_nest"),
        _dispatch_finding(rid, "large_method", "hf_size", queue_reason="not_file_lead"),
        _dispatch_finding(rid, "primitive_obsession", "hf_never", queue_reason="low_value_kind"),
        _dispatch_finding(
            rid, "nested_complexity", "hf_other", health_impact=0.2, line_start=200, line_end=260,
            details_json=json.dumps({"ccn": 12, "nloc": 50, "max_nesting": 5, "symbol_index": 1,
                                     "deepest_block": {"start": 210, "end": 250}}),
        ),
    ])
    await session.commit()
    return rid


async def _rows(session) -> dict[str, str]:
    found = await session.execute(
        select(HealthFinding.public_id, HealthFinding.status).where(
            HealthFinding.file_path == "src/big.py"
        )
    )
    return dict(found.all())


async def _big(session, rid: str, tmp_path) -> dict:
    data = (await build_living(session, rid, tmp_path, store_missing=True)).to_json()
    return next(
        i for i in _items(data).values()
        if i["rule"] == "finding" and i["locations"][0]["path"] == "src/big.py"
    )


@pytest.mark.parametrize(
    ("mark", "row", "reads"),
    [("ack", "acknowledged", "acknowledged"), ("done", "resolved", "done")],
)
async def test_an_answer_covers_every_finding_the_item_can_lead_with(
    async_session, tmp_path, mark, row, reads
) -> None:
    rid = await _seed_dispatch(async_session)
    item = await _big(async_session, rid, tmp_path)
    assert item["status"] == "open"
    out = await mark_item(async_session, rid, item["id"], mark, reason="a dispatch table")
    await async_session.commit()

    assert out["store"] == "health_finding"
    assert await _rows(async_session) == {
        "hf_ccn": row, "hf_nest": row, "hf_size": row, "hf_other": "open",
        "hf_never": "open",
    }
    await async_session.execute(
        delete(HealthFinding).where(HealthFinding.public_id == "hf_other")
    )
    await async_session.commit()
    after = await _big(async_session, rid, tmp_path)
    assert (after["id"], after["status"]) == (item["id"], reads)

    # A finding the answer never saw is still to do.
    async_session.add(_dispatch_finding(rid, "nested_complexity", "hf_new"))
    await async_session.commit()
    assert (await _big(async_session, rid, tmp_path))["status"] == "open"


async def test_a_false_positive_labels_one_detector_and_answers_the_item(
    async_session, tmp_path
) -> None:
    rid = await _seed_dispatch(async_session)
    item = await _big(async_session, rid, tmp_path)
    await mark_item(async_session, rid, item["id"], "false_positive", reason="a flat table")
    await async_session.commit()

    assert await _rows(async_session) == {
        "hf_ccn": "false_positive", "hf_nest": "open", "hf_size": "open", "hf_other": "open",
        "hf_never": "open",
    }
    after = await _big(async_session, rid, tmp_path)
    assert (after["id"], after["status"], after["status_reason"]) == (
        item["id"], "acknowledged", "a flat table",
    )

    async_session.add(_dispatch_finding(rid, "complex_conditional", "hf_new", health_impact=3.0))
    await async_session.commit()
    assert (await _big(async_session, rid, tmp_path))["status"] == "open"
    # The next answer is the one that counts.
    await mark_item(async_session, rid, item["id"], "done")
    await async_session.commit()
    assert set((await _rows(async_session)).values()) == {"false_positive", "resolved", "open"}
    assert await get_action_states(async_session, rid) == {}
