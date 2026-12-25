"""The living report over a real store: statuses from the mark stores, new and
resolved items against the stored report, and the exports that print it."""

from __future__ import annotations

import dataclasses

from sqlalchemy import delete, update

from repowise.core.analysis.health.grading import format_score
from repowise.core.persistence.models import (
    DocDriftFinding,
    GitCommitFile,
    HealthFileMetric,
    PerformanceOpportunity,
    Repository,
)
from repowise.core.report.first_look.living import build_living
from repowise.core.report.first_look.marks import mark_item
from repowise.core.report.first_look.render import render_first_look_markdown
from repowise.core.report.first_look.store import read_report_file, write_report_file
from repowise.core.report.first_look.write import render_document
from tests.unit.persistence.test_first_look_collect import SECRET, _seed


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
    # The commit did not move, so the dropped item is reclassified, not resolved.
    assert "## No longer listed since the first look (same commit)" in md
    assert "1 no longer listed (same commit), 1 done, 1 acknowledged, 1 new." in md
    assert SECRET not in md


async def _drop_perf_item(async_session, rid, tmp_path) -> dict:
    """The living report after the analysis stops listing the performance item."""
    await build_living(async_session, rid, tmp_path, store_missing=True)
    await async_session.execute(
        delete(PerformanceOpportunity).where(PerformanceOpportunity.opportunity_id == "perf1")
    )
    await async_session.commit()
    return await render_document(async_session, rid, await build_living(async_session, rid, tmp_path), prompts=False)


async def test_an_item_dropped_at_the_same_commit_reads_as_reclassified(async_session, tmp_path) -> None:
    rid = await _seed(async_session)
    doc = await _drop_perf_item(async_session, rid, tmp_path)

    (dropped,) = doc["baseline"]["resolved"]
    assert dropped["reason"] == "reclassified"
    md = render_first_look_markdown(doc)
    assert "Since the first look at cccccccc: 1 no longer listed (same commit)." in md
    assert "## No longer listed since the first look (same commit)" in md
    assert "Resolved since" not in md and " resolved." not in md
    assert "— reclassified, same commit" in md


async def test_an_item_dropped_after_a_new_commit_is_resolved_with_the_code_changed(
    async_session, tmp_path
) -> None:
    rid = await _seed(async_session)
    await build_living(async_session, rid, tmp_path, store_missing=True)
    (await async_session.get(Repository, rid)).head_commit = "d" * 40
    await async_session.commit()
    doc = await _drop_perf_item(async_session, rid, tmp_path)

    (dropped,) = doc["baseline"]["resolved"]
    assert dropped["reason"] == "code_changed"
    md = render_first_look_markdown(doc)
    assert "Since the first look at cccccccc: 1 resolved." in md
    assert "## Resolved since the first look" in md
    assert "— the code has changed" in md and "same commit" not in md


async def test_an_item_dropped_with_no_known_commit_says_nothing_of_why(async_session, tmp_path) -> None:
    rid = await _seed(async_session)
    (await async_session.get(Repository, rid)).head_commit = None
    await async_session.commit()
    doc = await _drop_perf_item(async_session, rid, tmp_path)

    (dropped,) = doc["baseline"]["resolved"]
    assert dropped["reason"] is None
    md = render_first_look_markdown(doc)
    assert "an unknown commit: 1 resolved." in md and "## Resolved since the first look" in md
    assert "same commit" not in md and "the code has changed" not in md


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
            HealthFileMetric.file_path.in_(["web/b.ts", "src/settings.py"]),
        )
        .values(code_origin="vendored")
    )
    await async_session.commit()

    data = (await build_living(async_session, rid, tmp_path)).to_json()
    assert cycle["id"] not in _items(data)
    assert cycle["id"] not in {i["id"] for i in data["baseline"]["resolved"]}
    # Security lists every origin, so the answered secret is still read.
    assert _items(data)[secret["id"]]["status"] == "done"
