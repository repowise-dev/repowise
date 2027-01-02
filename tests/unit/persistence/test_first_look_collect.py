"""The first-look collector over a real (in-memory) store.

One small repository with a finding in every section, plus the cases each
section must leave out: a test file's secret, tooling code, a lower dead-code
tier, a cause that may not lead, a cycle through tooling, vendor folders.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete

from repowise.core.persistence.models import (
    DeadCodeFinding,
    DocDriftFinding,
    FixEvent,
    GitCommit,
    GitCommitFile,
    GitMetadata,
    GraphNode,
    GraphNodeMembership,
    HealthFileMetric,
    HealthFinding,
    PerformanceOpportunity,
    RefactoringSuggestion,
    Repository,
    SecurityFinding,
)
from repowise.core.report.first_look.collect import collect_first_look
from repowise.core.report.first_look.context import repository_scope
from repowise.core.report.first_look.model import dead_code_ref, item_id, scoped_item_id
from repowise.core.report.first_look.prompts import render_item_prompt, render_report_prompt
from repowise.core.report.first_look.staleness import staleness
from repowise.core.report.first_look.store import load_report, store_report
from repowise.core.report.first_look.text import item_text, section_text
from tests.unit.persistence.helpers import insert_repo

SECRET = "Sup3rS3cretValue99"
NOW = datetime(2026, 11, 20, tzinfo=UTC)

_ORIGINS = {
    "src/settings.py": "production",
    "src/core.py": "production",
    "src/dead.py": "production",
    "src/orphan.py": "production",
    "src/maybe.py": "production",
    "src/repo.py": "production",
    "web/a.ts": "production",
    "ui/b.ts": "production",
    "web/c.ts": "production",
    "scripts/tool.py": "tooling",
    "scripts/dead_tool.py": "tooling",
    "tests/test_x.py": "test",
    "lib/json.hpp": "vendored",
    "vendor/lib.js": "vendored",
}


def _perf(
    rid: str, oid: str, path: str, *, may_lead: bool = True, eligible: bool = True
) -> PerformanceOpportunity:
    return PerformanceOpportunity(
        repository_id=rid, opportunity_id=oid, status="open", execution_context="production",
        actionability_state="plan_ready", plan_state="available",
        fix_strategy="batch_or_prefetch_io", boundary_kind="db", biomarker_type="io_in_loop",
        file_path=path, intervention_symbol=f"{path}::load", affected_call_sites_total=2,
        affected_files_total=1, queue_eligible=eligible, queue_value=3,
        details_json=json.dumps(
            {
                "may_lead": may_lead,
                "fix_rationale": "One query per row.",
                "facets": {"actionability_confidence": "medium", "loop_magnitude": "grows_with_data"},
                "plan": {
                    "effort_bucket": "M",
                    "steps": [{"order": 1, "action": "Batch the query", "file_path": path, "line": 40}],
                },
            }
        ),
    )


async def _seed(session) -> str:
    repo = await insert_repo(session)
    rid = repo.id
    repo.head_commit = "c" * 40
    session.add_all(
        HealthFileMetric(repository_id=rid, file_path=p, code_origin=o, score=5.0 + i * 0.1,
                         nloc=100, is_test=o == "test")
        for i, (p, o) in enumerate(_ORIGINS.items())
    )
    session.add_all(
        [
            SecurityFinding(repository_id=rid, file_path="src/settings.py", kind="hardcoded_password",
                            severity="high", snippet=f'PASSWORD = "{SECRET}"', line_number=4,
                            commit_sha=""),
            SecurityFinding(repository_id=rid, file_path="scripts/tool.py", kind="hardcoded_password",
                            severity="high", snippet=f'DB_PASSWORD = "{SECRET}x"', line_number=9,
                            commit_sha=""),
            SecurityFinding(repository_id=rid, file_path="tests/test_x.py", kind="hardcoded_password",
                            severity="high", snippet=f'PASSWORD = "{SECRET}y"', line_number=2,
                            commit_sha=""),
            *(
                DeadCodeFinding(repository_id=rid, kind="unused_export", file_path=path,
                                symbol_name=name, lines=10, confidence=0.9, safe_to_delete=True)
                for path, name in (("src/dead.py", "f1"), ("src/dead.py", "f2"), ("src/dead.py", "f3"),
                                   ("scripts/dead_tool.py", "g"))
            ),
            DeadCodeFinding(repository_id=rid, kind="unreachable_file", file_path="src/orphan.py",
                            lines=40, confidence=0.9, safe_to_delete=False),
            DeadCodeFinding(repository_id=rid, kind="unreachable_file", file_path="src/maybe.py",
                            lines=40, confidence=0.4, safe_to_delete=False),
            _perf(rid, "perf1", "src/repo.py"),
            _perf(rid, "perf2", "scripts/tool.py"),
            _perf(rid, "perf3", "src/core.py", may_lead=False),
            _perf(rid, "perf4", "src/core.py", eligible=False),
            DocDriftFinding(repository_id=rid, file_path="docs/guide.md", kind="path", line_number=5,
                            target="src/old.py", raw="src/old.py", confidence=0.9),
            GitCommitFile(repository_id=rid, sha="old", file_path="src/old.py"),
            *(
                GraphNodeMembership(repository_id=rid, node_id=n, node_type="file", scc_id=scc,
                                    scc_size=2)
                for scc, members in ((1, ("web/a.ts", "ui/b.ts")), (2, ("web/c.ts", "scripts/tool.py")),
                                     (3, ("web/d.ts", "web/e.ts")))
                for n in members
            ),
        ]
    )
    await session.commit()
    return rid


async def seed_hotspots(session, rid: str) -> None:
    """Two files bug fixes keep landing in, and a complex function in a third."""
    paths = {"src/hot.py": (40, 12), "src/warm.py": (20, 6)}
    session.add(GitCommit(repository_id=rid, sha="head", author_name="A", author_email="a@x.io",
                          committed_at=NOW, subject="chore: head"))
    session.add_all(
        GitCommit(repository_id=rid, sha=f"old{i}", author_name="A", author_email="a@x.io",
                  committed_at=NOW - timedelta(days=200 + i), subject="chore: old")
        for i in range(5)
    )
    # Quiet files, so the two stand out against the repository's own percentiles.
    session.add_all(
        GitMetadata(repository_id=rid, file_path=f"src/quiet{i}.py", commit_count_90d=2,
                    last_commit_at=NOW - timedelta(days=30), bug_magnet=False)
        for i in range(40)
    )
    session.add_all(
        FixEvent(repository_id=rid, fix_sha="q", file_path=f"src/quiet{i}.py", shape_kind="code_fix",
                 attribution="exact", committed_at=NOW - timedelta(days=30))
        for i in range(40)
    )
    for path, (commits, fixes) in paths.items():
        session.add(GitMetadata(repository_id=rid, file_path=path, commit_count_90d=commits,
                                last_commit_at=NOW - timedelta(days=1), bug_magnet=True))
        session.add(HealthFileMetric(repository_id=rid, file_path=path, code_origin="production",
                                     score=6.0, max_ccn=20, nloc=1500, line_coverage_pct=60.0,
                                     is_test=False))
        session.add_all(
            FixEvent(repository_id=rid, fix_sha=f"{path}{i}", file_path=path, shape_kind="code_fix",
                     attribution="exact", committed_at=NOW - timedelta(days=5 + i))
            for i in range(fixes)
        )
    session.add(GitMetadata(repository_id=rid, file_path="src/big.py", commit_count_90d=2,
                            last_commit_at=NOW - timedelta(days=30), bug_magnet=False))
    session.add(HealthFileMetric(repository_id=rid, file_path="src/big.py", code_origin="production",
                                 score=4.0, max_ccn=60, nloc=1261, is_test=False))
    session.add(
        HealthFinding(repository_id=rid, file_path="src/big.py", biomarker_type="complex_method",
                      severity="high", function_name="App.dispatch", health_impact=2.0,
                      line_start=10, line_end=120,
                      details_json=json.dumps({"ccn": 40, "nloc": 94, "max_nesting": 4,
                                               "deepest_block": {"start": 20, "end": 60}}))
    )
    await session.commit()


async def _do_next(session, rid: str) -> list[dict]:
    from repowise.core.persistence.crud.analysis.actions import load_actions_view

    return (await load_actions_view(session, rid))["horizons"]["week"]["actions"]


async def test_the_report_leads_with_what_do_next_leads_with(async_session) -> None:
    rid = await _seed(async_session)
    await seed_hotspots(async_session, rid)
    report = await collect_first_look(async_session, rid, now=NOW)
    lead = report.item(report.top[0])
    first = (await _do_next(async_session, rid))[0]
    assert (lead.rule, lead.locations[0].path) == ("fragile_file", "src/hot.py")
    assert (first["rule"], first["target"]["path"]) == ("fragile_file", "src/hot.py")
    assert lead.members[0].ref == first["id"] and lead.basis == "measured"
    text = item_text(lead)
    assert first["title"] in text and "12 of those were bug fixes" in text
    # The section lists the hotspots in the same order, ahead of the rest.
    health = _by_section(report)["health"]
    assert [i.locations[0].path for i in health[:2]] == ["src/hot.py", "src/warm.py"]
    assert await render_item_prompt(async_session, rid, lead)


async def test_a_row_naming_a_function_shows_that_functions_size(async_session) -> None:
    rid = await _seed(async_session)
    await seed_hotspots(async_session, rid)
    # Another class's method of the same name, longer than the one listed.
    async_session.add(
        HealthFinding(repository_id=rid, file_path="src/big.py", biomarker_type="long_method",
                      severity="low", function_name="Other.dispatch", health_impact=0.1,
                      line_start=200, line_end=700, details_json=json.dumps({"ccn": 3, "nloc": 400}))
    )
    await async_session.commit()
    health = _by_section(await collect_first_look(async_session, rid, now=NOW))["health"]
    row = next(i for i in health if i.locations[0].path == "src/big.py" and i.locations[0].symbol)
    assert (row.title_facts["ccn"], row.title_facts["nloc"]) == (40, 94)
    # A row about the file keeps the file's own.
    assert len([i for i in health if i.locations[0].path == "src/hot.py"]) == 1
    file_row = next(i for i in health if i.rule == "fragile_file")
    assert (file_row.title_facts["ccn"], file_row.title_facts["nloc"]) == (20, 1500)


def _by_section(report) -> dict[str, list]:
    return {s.key: list(s.items) for s in report.sections}


async def test_every_section_reads_the_rows_next_reads(async_session) -> None:
    rid = await _seed(async_session)
    report = await collect_first_look(async_session, rid, now=NOW)
    sections = _by_section(report)

    assert report.stamp.commit == "c" * 40
    assert report.stamp.generator == "template"
    assert report.unavailable == {}

    # One fix (check it is private, then rotate) covers both files: one item.
    (secret,) = sections["security"]
    assert [loc.path for loc in secret.locations] == ["scripts/tool.py", "src/settings.py"]
    # Scoped to the repository, so another repo's credentials item has another id.
    scope = await repository_scope(async_session, rid, None)
    assert secret.id == scoped_item_id(item_id("security", "credentials", ""), scope)
    assert secret.rules == ("hardcoded_password",)
    assert secret.title_facts["files"] == 2
    assert secret.severity == "plan"
    assert [m.store for m in secret.members] == ["action", "action"]
    assert report.item(report.top[0]).section == "security"

    perf = sections["performance"]
    assert [(i.locations[0].path, i.locations[0].line) for i in perf] == [("src/repo.py", 40)]
    assert perf[0].prompt.renderer == "perf_opportunity"

    dead = {i.rule: i for i in sections["dead_code"]}
    assert dead["safe_to_delete"].locations_total == 3
    assert dead["safe_to_delete"].prompt.renderer == "first_look_item"
    assert dead["safe_to_delete"].locations[0].path == "src/dead.py"
    assert dead["unreachable_file"].locations[0].path == "src/orphan.py"
    assert [m.ref for m in dead["safe_to_delete"].members] == [
        dead_code_ref("unused_export", f"f{n}", "src/dead.py") for n in (1, 2, 3)
    ]
    assert perf[0].members[0].ref == "perf1"
    assert len(sections["dead_code"]) == 2
    facts = report.section("dead_code").facts
    assert facts["batch_action_id"].startswith("act_")

    assert [i.locations[0].path for i in sections["docs"]] == ["docs/guide.md"]

    hygiene = {i.rule: i for i in sections["hygiene"]}
    assert [loc.path for loc in hygiene["import_cycle"].locations] == ["ui/b.ts", "web/a.ts"]
    assert report.section("hygiene").facts == {"cycles_inside_folder": 1}
    assert [loc.path for loc in hygiene["vendored_in_tree"].locations] == ["lib/json.hpp"]
    assert len(sections["hygiene"]) == 2

    assert "ownership" not in sections
    assert "decisions" not in sections


async def test_the_file_count_leaves_out_import_targets(async_session) -> None:
    rid = await _seed(async_session)
    async_session.add_all(
        [
            GraphNode(repository_id=rid, node_id="src/one.py", node_type="file", language="python"),
            GraphNode(repository_id=rid, node_id="web/two.ts", node_type="file", language="typescript"),
            # Packages and unparsed paths an import names are file nodes too.
            GraphNode(repository_id=rid, node_id="external:requests", node_type="file",
                      language="external"),
            GraphNode(repository_id=rid, node_id="gen/missing.py", node_type="file",
                      language="unknown"),
        ]
    )
    await async_session.commit()
    report = await collect_first_look(async_session, rid, now=NOW)
    assert report.repo["files"] == 2


async def test_history_only_leaves_out_a_secret_still_in_the_working_tree(async_session) -> None:
    rid = await _seed(async_session)
    async_session.add_all(
        [
            # The working-tree secret in src/settings.py, introduced at an
            # earlier line: already an item, not history-only.
            SecurityFinding(repository_id=rid, file_path="src/settings.py", kind="hardcoded_password",
                            severity="high", snippet=f'PASSWORD = "{SECRET}"', line_number=2,
                            commit_sha="a" * 40),
            SecurityFinding(repository_id=rid, file_path="src/gone.py", kind="hardcoded_password",
                            severity="high", snippet=f'PASSWORD = "{SECRET}z"', line_number=1,
                            commit_sha="b" * 40),
        ]
    )
    await async_session.commit()
    report = await collect_first_look(async_session, rid, now=NOW)
    assert report.section("security").facts["history_only"] == 1


async def test_no_item_or_prompt_holds_a_secret(async_session) -> None:
    rid = await _seed(async_session)
    report = await collect_first_look(async_session, rid, now=NOW)
    assert SECRET not in json.dumps(report.to_json())
    for item in _by_section(report)["security"]:
        # A group's prompt covers every location; each member's action prompt
        # would name one file.
        assert item.prompt.renderer == "first_look_item"
        prompt = await render_item_prompt(async_session, rid, item, flavor="claude-code")
        assert all(loc.path in prompt for loc in item.locations)
        assert SECRET not in prompt


async def test_non_production_code_is_left_out_outside_hygiene(async_session) -> None:
    rid = await _seed(async_session)
    report = await collect_first_look(async_session, rid, now=NOW)
    for section in report.sections:
        if section.key in ("security", "docs", "hygiene"):
            continue
        assert {i.origin for i in section.items} <= {"production"}, section.key


async def test_prompts_resolve_through_their_renderers(async_session) -> None:
    rid = await _seed(async_session)
    report = await collect_first_look(async_session, rid, now=NOW)
    sections = _by_section(report)
    perf = await render_item_prompt(async_session, rid, sections["performance"][0])
    assert "Batch the query" in perf and "src/repo.py:40" in perf
    cycle = next(i for i in sections["hygiene"] if i.rule == "import_cycle")
    assert "ui/b.ts" in await render_item_prompt(async_session, rid, cycle)
    whole = render_report_prompt(report)
    assert all(i.id in whole for i in report.items())


async def test_the_stored_report_round_trips_and_goes_stale(async_session) -> None:
    rid = await _seed(async_session)
    report = await collect_first_look(async_session, rid, now=NOW)
    await store_report(async_session, rid, report)
    await async_session.commit()
    assert (await load_report(async_session, rid)).to_json() == report.to_json()

    await async_session.execute(
        delete(SecurityFinding).where(SecurityFinding.file_path == "src/settings.py")
    )
    (await async_session.get(Repository, rid)).head_commit = "d" * 40
    await async_session.commit()
    found = await staleness(async_session, rid, report)
    scope = await repository_scope(async_session, rid, None)
    credentials = scoped_item_id(item_id("security", "credentials", ""), scope)
    # The credentials group keeps its id with one file fewer: changed, not fixed.
    assert found.fixed == () and found.new == ()
    assert found.changed == (credentials,)
    assert found.behind

    await async_session.execute(delete(SecurityFinding))
    await async_session.commit()
    found = await staleness(async_session, rid, report)
    assert found.fixed == (credentials,)


async def test_deletions_below_the_batch_floor_are_listed_and_counted(async_session) -> None:
    """Below the floor `next` makes no deletion action, but the report still
    lists the deletion-ready export its count names, with no batch prompt."""
    rid = await _seed(async_session)
    await async_session.execute(
        delete(DeadCodeFinding).where(DeadCodeFinding.symbol_name.in_(("f2", "f3")))
    )
    await async_session.commit()
    report = await collect_first_look(async_session, rid, now=NOW)
    section = report.section("dead_code")
    assert {i.rule for i in section.items} == {"safe_to_delete", "unreachable_file"}
    assert section.facts["safe"] == section.facts["safe_exports"] == 1
    assert section.facts["batch_action_id"] is None


async def test_empty_and_excellent_files_are_not_do_these_first(async_session) -> None:
    """The report's head is work someone can finish: neither a 10/10 refactor
    nor a file with no code to delete. Unknown line counts still get listed."""
    repo = await insert_repo(async_session)
    rid = repo.id
    repo.head_commit = "e" * 40
    async_session.add_all(
        [
            HealthFileMetric(repository_id=rid, file_path=path, code_origin="production",
                             score=score, nloc=nloc, is_test=False)
            for path, score, nloc in (
                ("src/perfect.py", 10.0, 100),  # Excellent: nothing to improve.
                ("src/empty.py", 1.0, 0),       # At risk, but no code to refactor.
                # The issue's repro: an empty `__init__.py` scored 10.0, caught by both filters.
                ("src/pkg/__init__.py", 10.0, 0),
                ("src/low.py", 2.0, 30),        # Genuine low-score work: stays.
                ("src/fair.py", 6.0, 50),       # Stays too.
            )
        ]
    )
    async_session.add_all(
        [
            DeadCodeFinding(repository_id=rid, kind="unreachable_file", file_path=path,
                            lines=lines, confidence=0.9, safe_to_delete=False)
            for path, lines in (
                ("src/empty_unreachable.py", 0),     # Nothing to delete.
                ("src/known_unreachable.py", 40),    # Stays.
                ("src/unknown_unreachable.py", None),  # Unknown lines: stays.
            )
        ]
    )
    await async_session.commit()
    report = await collect_first_look(async_session, rid, now=NOW)
    sections = _by_section(report)

    assert {i.locations[0].path for i in sections["health"]} == {"src/low.py", "src/fair.py"}
    assert {
        i.locations[0].path for i in sections["dead_code"] if i.rule == "unreachable_file"
    } == {"src/known_unreachable.py", "src/unknown_unreachable.py"}
    assert "src/empty_unreachable.py" not in str(report.to_json())


async def test_a_score_just_below_excellent_stays_on_the_to_do_list(async_session) -> None:
    """The band comes from the raw score, not the display rounding: 8.46 is
    Good even though it rounds to 8.5, so the file stays a do-these-first item."""
    repo = await insert_repo(async_session)
    rid = repo.id
    repo.head_commit = "f" * 40
    async_session.add(
        HealthFileMetric(repository_id=rid, file_path="src/just_below.py", code_origin="production",
                         score=8.46, nloc=100, is_test=False)
    )
    await async_session.commit()
    report = await collect_first_look(async_session, rid, now=NOW)
    (item,) = _by_section(report)["health"]
    assert item.locations[0].path == "src/just_below.py"
    assert item.title_facts["band"] == "good"


async def test_the_dead_code_section_lists_what_the_other_surfaces_list(async_session) -> None:
    """The default list, less a 0-line file, which names nothing to delete and
    so is not among the "other" findings either; the rest needs a look."""
    repo = await insert_repo(async_session)
    rid = repo.id
    repo.head_commit = "g" * 40
    async_session.add_all(
        [
            DeadCodeFinding(repository_id=rid, kind="unreachable_file",
                            file_path="src/doubt.py", lines=40, confidence=0.4,
                            safe_to_delete=False),
            DeadCodeFinding(repository_id=rid, kind="unreachable_file",
                            file_path="src/empty.py", lines=0, confidence=0.9,
                            safe_to_delete=False),
            DeadCodeFinding(repository_id=rid, kind="unreachable_file",
                            file_path="src/listed.py", lines=40, confidence=0.9,
                            safe_to_delete=False),
            DeadCodeFinding(repository_id=rid, kind="unreachable_file",
                            file_path="src/likely.py", lines=9, confidence=0.5,
                            safe_to_delete=False),
        ]
    )
    await async_session.commit()
    report = await collect_first_look(async_session, rid, now=NOW)
    block = report.section("dead_code")
    assert {i.locations[0].path for i in block.items if i.rule == "unreachable_file"} == {
        "src/listed.py",
        "src/likely.py",
    }
    assert (block.facts["open_findings"], block.facts["need_a_look"]) == (3, 1)
    assert block.facts["not_listed"] == 0
    text = section_text(block)
    assert "in the app" not in text
    assert "1 less certain, for review: `repowise dead-code --min-confidence 0.4`" in text


async def test_a_batched_callee_is_placed_at_its_call_site(async_session) -> None:
    """A C# interface method called in a loop elsewhere: the item points at the
    call in the caller's file and function, never the caller's line in the
    interface file (which may be far shorter than that line)."""
    repo = await insert_repo(async_session)
    rid = repo.id
    iface = "src/Services/IStateService.cs"
    caller = "src/Import/ImportManager.cs"
    async_session.add_all(
        [
            *(
                HealthFileMetric(repository_id=rid, file_path=p, code_origin="production",
                                 score=6.0, nloc=80, is_test=False)
                for p in (iface, caller)
            ),
            PerformanceOpportunity(
                repository_id=rid, opportunity_id="perf_iface", status="open",
                execution_context="production", actionability_state="advisory",
                plan_state="available", fix_strategy="batch_or_prefetch_io",
                boundary_kind="network", biomarker_type="io_in_loop", file_path=iface,
                intervention_symbol=f"{iface}::IStateService::GetByCountryAsync",
                affected_call_sites_total=2, affected_files_total=2, queue_eligible=True,
                queue_value=2,
                details_json=json.dumps(
                    {
                        "may_lead": True,
                        "plan": {
                            "steps": [
                                {"order": 1, "action": "Add a form that takes every key at once",
                                 "symbol": f"{iface}::IStateService::GetByCountryAsync",
                                 "file_path": iface, "line": None},
                                {"order": 2, "action": "Batch the call",
                                 "symbol": f"{caller}::ImportManager::ImportStatesAsync",
                                 "file_path": caller, "line": 3042, "loop_line": 3018},
                            ]
                        },
                    }
                ),
            ),
        ]
    )
    await async_session.commit()
    report = await collect_first_look(async_session, rid, now=NOW)
    (item,) = _by_section(report)["performance"]

    assert item.title_facts["symbol"] == "IStateService::GetByCountryAsync"
    assert item.locations[0].to_json() == {
        "path": caller, "line": 3042, "symbol": "ImportManager::ImportStatesAsync"
    }
    assert item.link.params == {"path": caller, "line": 3042}
    prompt = await render_item_prompt(async_session, rid, item)
    assert f"{iface}:3042" not in prompt and f"{caller}:3042" in prompt


async def test_a_cycle_names_the_cut_its_plan_found(async_session) -> None:
    rid = await _seed(async_session)
    plan = {
        "cycle": ["ui/b.ts", "web/a.ts"],
        "cut_edges": [{"from": "web/a.ts", "to": "ui/b.ts", "names": ["Badge"]}],
        "equal_cuts": [{"from": "ui/b.ts", "to": "web/a.ts"}],
    }
    async_session.add(
        RefactoringSuggestion(repository_id=rid, file_path="ui/b.ts", refactoring_type="break_cycle",
                              target_symbol="cycle[2]", confidence="high", plan_json=json.dumps(plan))
    )
    await async_session.commit()
    sections = _by_section(await collect_first_look(async_session, rid, now=NOW))
    cycle = next(i for i in sections["hygiene"] if i.rule == "import_cycle")
    assert cycle.title_facts == {
        "files": 2, "cut_in": "web/a.ts", "cut_import_of": "ui/b.ts", "imports_only": ["Badge"],
        "other_cuts_as_light": True,
    }
    assert cycle.link.params["path"] == cycle.locations[0].path == "web/a.ts"


def test_the_loop_whose_link_imports_least_leads() -> None:
    from repowise.core.report.first_look.sections.hygiene import _weight

    one_name, seven_names = {"cut_in": "a", "imports_only": ["x"]}, {"cut_in": "a", "imports_names": 7}
    whole_module, no_single_link = {"cut_in": "a"}, {}
    ranked = sorted(
        [(2, no_single_link), (2, whole_module), (2, seven_names), (9, one_name), (3, one_name)],
        key=lambda loop: -_weight(*loop),
    )
    assert ranked == [
        (9, one_name), (3, one_name), (2, seven_names), (2, whole_module), (2, no_single_link)
    ]
    # Every loop stays ahead of the vendored-folder item, whose weight is 0.
    assert _weight(*ranked[-1]) > 0


async def test_a_hotspot_an_answer_brings_into_do_next_has_a_row() -> None:
    from types import SimpleNamespace

    from repowise.core.report.first_look.sections import health

    actions = {
        name: SimpleNamespace(
            action_id=name, rule="fragile_file", identity="", target_kind="file",
            target_path=f"src/{name}.py", title=name, impact="", confidence="medium",
            tier="plan", effort="M", effective_priority=1.0, fingerprint="f",
        )
        for name in ("a", "b")
    }
    ctx = SimpleNamespace(
        # ``b`` was past the list's cap until ``a`` was answered.
        order={"a": 0}, places={"b": 0}, facts=SimpleNamespace(files={}), rules=None,
        is_production=lambda _p: True, origin=lambda _p: "production", metric=lambda _p: None,
    )
    rule = lambda _facts, _ctx: SimpleNamespace(actions=tuple(actions.values()))  # noqa: E731
    was, health.CODE_RULES = health.CODE_RULES, (rule,)
    try:
        items = health._code_items(ctx)
    finally:
        health.CODE_RULES = was
    assert [(i.locations[0].path, i.place) for i in items] == [("src/a.py", None), ("src/b.py", 0)]


def test_a_functions_size_is_never_another_classs() -> None:
    from repowise.core.report.first_look.sections.health import _shape

    a, b, load = {"ccn": 40}, {"ccn": 3}, {"ccn": 7}
    shapes = {"x.py": {"A.run": a, "B.run": b, "load": load, "C.save": a}}
    assert _shape(shapes, "x.py", "B::run") == b
    assert _shape(shapes, "x.py", "run") == {}  # either could be meant
    assert _shape(shapes, "x.py", "D.save") == {}  # another class's
    assert _shape(shapes, "x.py", "save") == a and _shape(shapes, "x.py", "D.load") == load
