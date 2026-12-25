"""The first-look template text: one writer per rule, written from facts only."""

from __future__ import annotations

import json
import typing

import pytest

from repowise.core.analysis.actions.rules.hygiene import PUBLIC_ENV_KIND, SECRET_KINDS
from repowise.core.analysis.health.fix_first.model import FixKind
from repowise.core.report.first_look import rank
from repowise.core.report.first_look.model import (
    FirstLookReport,
    Item,
    Link,
    Location,
    PromptRef,
    SectionBlock,
    Stamp,
    file_link,
    item_id,
    section_cap,
)
from repowise.core.report.first_look.render import (
    render_first_look_html,
    render_first_look_markdown,
    route_path,
)
from repowise.core.report.first_look.text import (
    TITLES,
    generic_item,
    has_writer,
    item_text,
    template_prose,
)
from repowise.core.report.first_look.write import with_prose

#: Every ``(section, rule)`` the built-in sections emit; the performance rule
#: is any marker, so one stands for all.
BUILT_IN_RULES: list[tuple[str, str]] = [
    *(("security", k) for k in SECRET_KINDS),
    ("security", PUBLIC_ENV_KIND),
    ("performance", "io_in_loop"),
    ("performance", "membership_test_against_list_in_loop"),
    *(("health", k) for k in typing.get_args(FixKind) if k != "perf_fix"),
    ("health", "lowest_health_file"),
    ("tests", "fragile_measured_coverage"),
    ("dead_code", "safe_to_delete"),
    ("dead_code", "unreachable_file"),
    ("docs", "broken_doc_refs"),
    ("decisions", "stale_decision"),
    ("hygiene", "import_cycle"),
    ("hygiene", "vendored_in_tree"),
    ("ownership", "bus_factor"),
]

_FACTS: dict[str, dict] = {
    "hardcoded_password": {"kind": "hardcoded_password", "locations": 1},
    "hardcoded_secret": {"kind": "hardcoded_secret", "locations": 2},
    PUBLIC_ENV_KIND: {"kind": PUBLIC_ENV_KIND, "locations": 1},
    "io_in_loop": {"symbol": "load", "role": "request", "call_sites": 2, "steps": 1},
    "membership_test_against_list_in_loop": {"symbol": "scan", "call_sites": 1, "steps": 1},
    "refactor": {
        "symbol": "build",
        "title": "Split build into 6 helpers",
        "facts": {"finding": "Complex method", "size": "CCN 49, 202 lines",
                  "files that import its file": "1", "changes in 90 days": "3"},
        "verify": "pytest tests/test_build.py",
    },
    "finding": {
        "symbol": "Big",
        "title": "Break up Big (CCN 138, 536 lines)",
        "facts": {"finding": "Complex method", "size": "CCN 138, 536 lines",
                  "files that import its file": "75", "changes in 90 days": "6"},
        "verify": None,
    },
    "lowest_health_file": {"score": 1.0, "band": "at_risk", "nloc": 300},
    "fragile_measured_coverage": {"line_pct": 12.5, "fix_commits_90d": 4, "commits_90d": 9},
    "safe_to_delete": {"symbols": 3, "lines": 30},
    "unreachable_file": {"lines": 40, "check_first": True},
    "broken_doc_refs": {"references": 2, "kinds": ["anchor"],
                        "targets": ["docs/a.md#gone", "docs/a.md#also-gone"]},
    "stale_decision": {"title": "Use one queue"},
    "import_cycle": {"files": 2},
    "vendored_in_tree": {"files": 1},
    "bus_factor": {"components": 4, "bus_factor_1": 1},
}


def _item(section: str, rule: str, path: str = "docs/a.md", *, severity: str = "plan") -> Item:
    return Item(
        id=item_id(section, rule, path),
        section=section,
        rule=rule,
        title_facts=_FACTS.get(rule, {}),
        locations=(Location(path, 3, "f"), Location(path, 9, "g")),
        locations_total=2,
        confidence="high",
        basis="inferred",
        severity=severity,
        effort="S",
        link=file_link(path, 3),
        prompt=PromptRef("first_look_item"),
        fingerprint="f",
    )


def _report(items: list[Item], facts: dict[str, dict] | None = None) -> FirstLookReport:
    by: dict[str, list[Item]] = {}
    for i in items:
        by.setdefault(i.section, []).append(i)
    blocks = tuple(
        SectionBlock(k, rank.order_items(v), (facts or {}).get(k, {})) for k, v in by.items()
    )
    return FirstLookReport(
        stamp=Stamp("a" * 40, "2026-11-20T00:00:00+00:00", "2026-11-20T00:00:00+00:00"),
        repo={"name": "shop", "files": 10, "health": {"score": 7.7, "band_label": "Good"}},
        sections=blocks,
        top=rank.top_items(blocks),
    )


@pytest.mark.parametrize(("section", "rule"), BUILT_IN_RULES)
def test_every_built_in_rule_has_its_own_text(section: str, rule: str) -> None:
    assert has_writer(section, rule)
    item = _item(section, rule, severity="act_now" if section == "security" else "plan")
    text = item_text(item)
    assert text and text != generic_item(item)
    assert "—" not in text and "None" not in text


def test_a_rule_no_writer_knows_reads_the_explicit_fallback() -> None:
    item = _item("plugin_section", "license_risk", "src/x.py")
    assert not has_writer("plugin_section", "license_risk")
    assert item_text(item) == generic_item(item) == "License risk in `src/x.py`."


def test_prose_has_the_contract_shape_and_covers_every_item() -> None:
    items = [_item(s, r, f"src/{r}.py") for s, r in BUILT_IN_RULES]
    report = _report(items)
    prose = template_prose(report)
    assert prose["writer"] == "template"
    assert set(prose) >= {"writer", "summary", "sections", "items", "setup"}
    assert set(prose["items"]) == {i.id for i in items}
    assert set(prose["sections"]) == {s.key for s in report.sections}
    assert prose["titles"]["health"] == TITLES["health"]
    assert "—" not in json.dumps(prose, ensure_ascii=False)


def test_security_says_rotate_and_prints_no_value() -> None:
    report = _report([_item("security", "hardcoded_password", "cfg.py", severity="act_now")])
    prose = template_prose(report)
    intro = prose["sections"]["security"]
    assert "git history" in intro and "Rotate" in intro
    assert "value redacted" in next(iter(prose["items"].values()))


def test_a_keyword_secret_says_check_before_rotating() -> None:
    report = _report([_item("security", "hardcoded_secret", "cfg.py", severity="plan")])
    prose = template_prose(report)
    assert prose["sections"]["security"].startswith("1 tracked file holds a hard-coded secret. Check")
    assert next(iter(prose["items"].values())).startswith(
        "Check whether the 2 hard-coded secrets (values redacted) are private credentials"
    )


def test_a_provider_key_says_rotate() -> None:
    report = _report([_item("security", "aws_access_key", "cfg.py", severity="act_now")])
    prose = template_prose(report)
    assert "holds an AWS access key. Deleting" in prose["sections"]["security"]
    assert next(iter(prose["items"].values())).startswith("Rotate the 2 AWS access keys")


def test_empty_security_says_no_live_secrets() -> None:
    block = SectionBlock("security", (), {"history_only": 0})
    report = FirstLookReport(Stamp(None, None, "t"), {"name": "r"}, (block,))
    assert template_prose(report)["sections"]["security"] == "No live secrets in tracked files."


def test_numbers_carry_units_and_denominators() -> None:
    perf = [_item("performance", "io_in_loop", "src/a.py")]
    report = _report(perf, {"performance": {"production_causes": 235}})
    assert template_prose(report)["sections"]["performance"] == (
        "1 cause is worth fixing now, of 235 found in production code."
    )
    anchors = item_text(_item("docs", "broken_doc_refs", "docs/a.md"))
    assert anchors == "2 anchors that match no heading: `#gone`, `#also-gone`."


def test_header_and_summary_print_one_health_figure() -> None:
    from dataclasses import replace

    report = _report([_item("hygiene", "import_cycle", "src/m.py")])
    report = replace(report, repo={**report.repo, "health": {"score": 7.65, "band_label": "Good"}})
    doc = {**with_prose(report).to_json(), "prompts": {}, "app_url": None}
    md = render_first_look_markdown(doc)
    # 7.65 prints as 7.6 in both places, never 7.7 in the header beside 7.6 below it.
    assert "health 7.6/10 (Good)" in md
    assert "Health is 7.6 out of 10" in md
    assert "7.7" not in md
    assert "health 7.6/10 (Good)" in render_first_look_html(doc)


def test_markdown_caps_a_section_and_groups_dead_code_by_file() -> None:
    items = [_item("hygiene", "import_cycle", f"src/m{n}.py") for n in range(section_cap("hygiene") + 3)]
    dead = _item("dead_code", "safe_to_delete", "src/dead.py")
    report = with_prose(_report([*items, dead]))
    doc = {**report.to_json(), "prompts": {}, "app_url": None}
    md = render_first_look_markdown(doc)
    assert "3 more in the app." in md
    assert "`src/dead.py:3` (f)" in md  # one chip per place, its symbols beside it
    assert "](" not in md  # no server known: plain path:line, no links


def test_links_come_from_route_keys_when_the_app_is_known() -> None:
    item = _item("hygiene", "import_cycle", "src/a b.py")
    report = with_prose(_report([item]))
    doc = {**report.to_json(), "prompts": {item.id: "Do it."}, "app_url": "http://h:3000/repos/r1"}
    md = render_first_look_markdown(doc)
    assert "[`src/a b.py:3`](http://h:3000/repos/r1/files/src/a%20b.py?line=3)" in md
    # The Markdown export carries no prompt; the HTML page does.
    assert "<details>" not in md and "Do it." not in md
    html = render_first_look_html(doc)
    assert "Do it." in html
    assert 'href="http://h:3000/repos/r1/files/src/a%20b.py?line=3"' in html
    assert "default-src 'none'" in html and "<script" not in html
    assert "prefers-color-scheme: dark" in html
    assert route_path("dead_code", {}) == "code-health?tab=dead-code"
    assert route_path("decision", {"id": "d/1"}) == "decisions/d%2F1"
    assert route_path(Link("health_file", {"path": "a.py"}).route, {"path": "a.py"}) == (
        "code-health?file=a.py"
    )


def test_only_act_now_is_marked() -> None:
    now = _item("security", "hardcoded_password", "a.py", severity="act_now")
    later = _item("hygiene", "import_cycle", "b.py")
    report = with_prose(_report([now, later]))
    html = render_first_look_html({**report.to_json(), "prompts": {}})
    assert html.count('class="badge now"') == 1


def test_assessment_formats_leave_the_first_look_renderers_out() -> None:
    import click

    from repowise.cli.commands.report_assessment_cmd import _renderer

    with pytest.raises(click.BadParameter) as err:
        _renderer("first-look-html")
    assert "first-look" not in str(err.value).split("available:", 1)[1]


def test_stored_prose_keeps_its_text_and_gaps_read_the_template() -> None:
    item = _item("hygiene", "import_cycle", "src/a.py")
    report = _report([item])
    older = FirstLookReport.from_json(
        {**report.to_json(), "prose": {"writer": "m1", "summary": "", "items": {}}}
    )
    prose = with_prose(older).prose
    assert prose["writer"] == "m1"
    assert prose["summary"] == template_prose(report)["summary"]
    assert prose["items"][item.id] == item_text(item)


def test_a_cycle_names_the_link_that_opens_it() -> None:
    import dataclasses

    plain = _item("hygiene", "import_cycle", "src/a.py")
    cut = {"files": 4, "cut_in": "app/ui/Crumb.tsx", "cut_import_of": "app/menus/useMenu.ts",
           "imports_only": ["useMenu"]}
    one = dataclasses.replace(plain, title_facts=cut)
    two = dataclasses.replace(
        plain, title_facts={**cut, "or_cut_in": "app/menus/useMenu.ts", "or_cut_import_of": "app/ui/Crumb.tsx"}
    )
    lead = (
        "4 files in different folders import each other in a loop, so none can be moved or tested "
        "without the rest. "
    )
    assert item_text(plain).endswith("Move what they share into a module none of them imports back.")
    assert item_text(one) == (
        lead + "One link opens it: `Crumb.tsx` imports only `useMenu` from `useMenu.ts`."
    )
    many = dataclasses.replace(plain, title_facts={**cut, "other_cuts_as_light": True})
    assert item_text(many) == (
        lead + "Any one of several links opens it, such as this one: "
        "`Crumb.tsx` imports only `useMenu` from `useMenu.ts`."
    )
    assert item_text(two) == (
        lead + "Either of two links opens it: `Crumb.tsx` imports only `useMenu` from "
        "`useMenu.ts`, or `useMenu.ts` imports `Crumb.tsx`."
    )


def test_two_files_of_one_name_are_told_apart() -> None:
    import dataclasses

    cut = {"files": 2, "cut_in": "web/api/index.ts", "cut_import_of": "web/ui/index.ts"}
    item = dataclasses.replace(_item("hygiene", "import_cycle", "a.ts"), title_facts=cut)
    assert item_text(item).endswith("`api/index.ts` imports `ui/index.ts`.")


def test_cycles_inside_one_folder_are_a_count() -> None:
    import dataclasses

    report = _report([_item("hygiene", "import_cycle", "src/a.py")])
    lead = "1 static import cycle ties folders together that should depend one way."
    assert template_prose(report)["sections"]["hygiene"] == lead
    block = dataclasses.replace(report.sections[0], facts={"cycles_inside_folder": 6})
    counted = dataclasses.replace(report, sections=(block,))
    assert template_prose(counted)["sections"]["hygiene"] == (
        f"{lead} 6 more stay inside one folder."
    )


def test_a_fragile_file_is_named_in_its_own_sentence() -> None:
    text = item_text(_item("tests", "fragile_measured_coverage", "src/pkg/billing.py"))
    assert text.startswith("`billing.py` is 12.5% covered, yet 4 of its 9 commits")


def test_the_summary_is_a_conclusion_that_names_where_to_start() -> None:
    fragile = _item("tests", "fragile_measured_coverage", "src/pkg/billing.py")
    report = _report([fragile], {"tests": {"files_measured": 3, "line_pct": 90.0}})
    report = FirstLookReport.from_json(
        {
            **report.to_json(),
            "repo": {
                **report.repo,
                "headline_facts": [
                    {"id": "defect_accuracy", "hits": 20, "k": 20, "window_days": 180}
                ],
            },
        }
    )
    summary = template_prose(report)["summary"]
    assert summary == (
        "Health is 7.7 out of 10, Good. The risk is concentrated: every one of the 20 "
        "lowest-scoring files needed a bug fix in the last 6 months. Start with "
        "`billing.py`, where bug fixes keep landing."
    )
    assert "Found:" not in summary and "comes first" not in summary


def test_the_summary_rotates_provider_keys_and_checks_keyword_matches() -> None:
    from repowise.core.analysis.security.paths import is_provider_key

    provider = next(k for k in SECRET_KINDS if is_provider_key(k))
    key = _item("security", provider, "src/billing.py", severity="act_now")
    match = _item("security", "hardcoded_password", "src/seed.py", severity="act_now")

    only_match = template_prose(_report([match]))["summary"]
    assert "2 hard-coded credentials in tracked files need checking first." in only_match
    assert "rotating" not in only_match and "live secret" not in only_match
    assert "which holds a hard-coded credential to check" in only_match

    both = template_prose(_report([key, match]))["summary"]
    assert (
        "2 live secrets in tracked files need rotating first, and 2 hard-coded "
        "credentials need checking."
    ) in both


def test_the_multiplier_reads_one_decimal() -> None:
    from repowise.core.report.first_look.text import _defect_line

    line = _defect_line({"hits": 20, "k": 20, "window_days": 180, "lift": 5.86, "base_rate": 0.17})
    assert "5.9x the 17% baseline" in line


def test_standing_conditions_never_enter_start_here() -> None:
    owners = _item("ownership", "bus_factor", "src/a.py", severity="act_now")
    decision = _item("decisions", "stale_decision", "docs/adr.md")
    cycle = _item("hygiene", "import_cycle", "src/b.py")
    report = _report([owners, decision, cycle])
    assert report.top == (cycle.id,)


def test_decisions_list_five_and_count_the_rest() -> None:
    from repowise.core.report.first_look.model import section_cap

    items = [_item("decisions", "stale_decision", f"docs/adr{n}.md") for n in range(8)]
    report = with_prose(_report(items, {"decisions": {"accepted": 20}}))
    assert section_cap("decisions") == 5 and section_cap("hygiene") == 10
    assert report.prose["sections"]["decisions"] == (
        "8 of the 20 accepted decisions to review: the files they govern changed after they "
        "were accepted. Check that each still holds, these 5 first."
    )
    md = render_first_look_markdown({**report.to_json(), "prompts": {}, "app_url": None})
    assert "3 more in the app." in md


def test_an_intro_that_describes_its_section_is_refused() -> None:
    from repowise.core.report.first_look.llm import describes_section

    assert describes_section("The hygiene section has 2 items.")
    assert not describes_section("Two import cycles tie modules together.")


def test_a_functions_importers_are_its_files() -> None:
    """No file imports a function on its own: the count reads as its file's."""
    text = item_text(_item("health", "finding", "src/big.py"))
    assert "its file is imported by 75 files" in text
    assert "import it" not in text


def test_a_low_scoring_file_names_the_command_that_lists_its_findings() -> None:
    text = item_text(_item("health", "lowest_health_file", "src/big.py"))
    assert "`repowise health --file src/big.py`" in text
    spaced = item_text(_item("health", "lowest_health_file", "src/my page.py"))
    assert "`repowise health --file 'src/my page.py'`" in spaced


def test_the_report_prompt_lists_tasks_with_their_text_and_says_what_it_cut() -> None:
    from repowise.core.report.first_look.prompts import render_report_prompt

    cap = section_cap("hygiene")
    cycles = [_item("hygiene", "import_cycle", f"src/m{n}.py") for n in range(cap + 3)]
    owner = _item("ownership", "bus_factor", "")
    report = _report([*cycles, owner])
    prompt = render_report_prompt(report)
    lead = report.section("hygiene").items[0]

    assert f"## Items ({cap} of {cap + 3})" in prompt
    assert "The other 3 open tasks are in `repowise report repo --format json`" in prompt
    first = next(line for line in prompt.splitlines() if line.startswith("1. "))
    assert first.endswith(item_text(lead)) and f"(`{lead.id}`)" in first
    # A standing condition is no task: it stays out of the list, unless its
    # own section's prompt was asked for.
    assert owner.id not in prompt
    assert owner.id in render_report_prompt(report, standing=True)


def test_bus_factor_wording_says_what_the_figure_measures() -> None:
    owner = _item("ownership", "bus_factor", "")
    report = _report([owner], {"ownership": {"components": 4}})
    intro = template_prose(report)["sections"]["ownership"]
    # Bus factor 1: one primary owner holds over half the owned files, not all of them.
    assert intro.startswith("In 1 of 4 components, one person is the primary owner of over half the owned")
    assert "rests on one person" not in intro and "rest on one person" not in intro
    assert item_text(owner).startswith("In 1 of 4 components, one person is the primary owner")
