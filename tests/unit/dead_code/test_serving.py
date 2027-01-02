"""Serving stored dead-code findings: filters, tiers, rollups, serialization."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

from repowise.core.analysis.dead_code.risk_factors import (
    LIST_FLOOR,
    SAFE_CONFIDENCE_THRESHOLD,
)
from repowise.core.analysis.dead_code.serving import (
    DEFAULT_EXCLUDED_KINDS,
    DETAIL_FIELDS,
    EVERYTHING_STORED,
    SUMMARY_SCOPE,
    TIER_FLOORS,
    FindingFilters,
    apply_filters,
    build_summary,
    build_tiers,
    compute_impact,
    cross_repo_cut,
    dead_code_finding_id,
    excluded_kinds,
    finding_order,
    is_safe,
    last_meaningful_change,
    merge_summary_counts,
    need_a_look_text,
    rollup_by_directory,
    rollup_by_owner,
    safe_only_note,
    serialize_finding,
    serve_findings,
    split_listed,
    summary_counts,
)


def _row(path: str, confidence: float, **overrides) -> dict:
    row = {
        "id": f"uuid-{path}-{confidence}",
        "kind": "unused_export",
        "file_path": path,
        "symbol_name": "thing",
        "symbol_kind": "function",
        "start_line": 1,
        "end_line": 10,
        "confidence": confidence,
        "reason": "no references",
        "safe_to_delete": True,
        "lines": 10,
        "last_commit_at": datetime(2026, 1, 2, tzinfo=UTC),
        "commit_count_90d": 0,
        "primary_owner": "Ada",
        "age_days": 400,
    }
    row.update(overrides)
    return row


_ROWS = [
    _row("src/a/one.py", 0.9),
    _row("src/a/two.py", 0.95, lines=3),
    _row("src/b/three.py", 0.5, primary_owner="Grace"),
    _row("lib/four.py", 0.2, primary_owner=None, kind="unreachable_file"),
    _row("src/b/five.py", 0.9, lines=40),
]


def _filters(**overrides) -> FindingFilters:
    base = {
        "kind": None,
        "safe_only": False,
        "min_confidence": 0.0,
        "directory": None,
        "owner": None,
        "excluded_kinds": set(),
    }
    base.update(overrides)
    return FindingFilters(**base)


def test_tier_floors_are_the_engine_thresholds() -> None:
    assert TIER_FLOORS == {
        "high": SAFE_CONFIDENCE_THRESHOLD,
        "medium": LIST_FLOOR,
        "low": 0.0,
    }


def test_excluded_kinds_follow_the_scope_flags() -> None:
    assert {"unused_internal"} == DEFAULT_EXCLUDED_KINDS
    assert excluded_kinds(
        no_unreachable=True,
        no_unused_exports=True,
        include_internals=True,
        include_zombie_packages=False,
    ) == {"unreachable_file", "unused_export", "zombie_package"}


def test_apply_filters_reads_rows_and_mappings_alike() -> None:
    namespaces = [SimpleNamespace(**r) for r in _ROWS]
    for rows in (_ROWS, namespaces):
        assert len(apply_filters(rows, _filters(min_confidence=LIST_FLOOR))) == 4
        assert len(apply_filters(rows, _filters(kind="unreachable_file"))) == 1
        assert len(apply_filters(rows, _filters(excluded_kinds={"unused_export"}))) == 1
        assert len(apply_filters(rows, _filters(directory="src/a/"))) == 2
        assert len(apply_filters(rows, _filters(owner="grace"))) == 1


def test_the_stored_floor_asks_for_everything_stored() -> None:
    # A cut takes a row under the floor it was stored at; the command that
    # promises "N more" has to list it.
    assert _filters(min_confidence=EVERYTHING_STORED).applied()["min_confidence"] == 0.4
    kept = apply_filters(_ROWS, _filters(min_confidence=EVERYTHING_STORED))
    listed, rest = split_listed(_ROWS)
    assert len(kept) == len(listed) + len(rest) == len(_ROWS)
    assert [f["file_path"] for f in rest] == ["lib/four.py"]


def test_need_a_look_text_counts_one_and_many() -> None:
    assert need_a_look_text(0, "x") is None
    assert need_a_look_text(1, "x") == "1 less certain, for review: x"
    assert need_a_look_text(12, "x") == "12 less certain, for review: x"


def test_the_order_is_confidence_then_lines_then_path() -> None:
    rows = [
        _row("b.py", 0.9, lines=5),
        _row("a.py", 0.9, lines=5),
        _row("z.py", 0.9, lines=50),
        _row("y.py", 0.95, lines=1),
    ]
    assert [r["file_path"] for r in sorted(rows, key=finding_order)] == [
        "y.py",
        "z.py",
        "a.py",
        "b.py",
    ]


def test_applied_echoes_only_what_differs_from_the_defaults() -> None:
    defaults = _filters(min_confidence=LIST_FLOOR, excluded_kinds=DEFAULT_EXCLUDED_KINDS)
    assert defaults.applied() == {}
    summary: dict = {}
    defaults.summarize(summary)
    assert summary == {"scope": SUMMARY_SCOPE}

    narrowed = _filters(kind="unused_export", safe_only=True, directory="src", owner="Ada")
    assert narrowed.applied() == {
        "kind": "unused_export",
        "safe_only": True,
        "min_confidence": 0.0,
        "directory": "src",
        "owner": "Ada",
    }


def test_build_summary_counts_the_list_and_what_needs_a_look() -> None:
    summary = build_summary(summary_counts(_ROWS), 2, _filters(), {})
    assert summary["total_findings"] == 4
    assert summary["need_a_look"] == 1
    assert summary["filtered_findings"] == 2
    assert summary["by_kind"] == {"unused_export": 4}
    # With nothing left out the key costs an answer no tokens.
    assert "need_a_look" not in build_summary(summary_counts(_ROWS[:2]), 2, _filters(), {})
    assert list(summary)[:6] == [
        "total_findings",
        "need_a_look",
        "filtered_findings",
        "deletable_lines",
        "safe_to_delete_count",
        "by_kind",
    ]
    assert "withheld_types" not in summary


def test_safe_only_note_explains_an_empty_safe_only_view() -> None:
    unproven = [_row("src/a/one.py", 0.6, safe_to_delete=False)]
    summary = build_summary(summary_counts(unproven), 0, _filters(safe_only=True), {})
    assert summary["safe_only_note"] == safe_only_note(1, 0)
    assert "1 finding(s), none safe to delete" in summary["safe_only_note"]

    # Safe rows exist, nothing to explain; nor when there are no findings.
    safe = build_summary(summary_counts(_ROWS), 3, _filters(safe_only=True), {})
    assert "safe_only_note" not in safe
    empty = build_summary(summary_counts([]), 0, _filters(safe_only=True), {})
    assert "safe_only_note" not in empty
    # Without safe_only the summary never carries it.
    assert "safe_only_note" not in build_summary(summary_counts(unproven), 1, _filters(), {})


def test_a_withheld_type_names_where_it_was_measured() -> None:
    # The reason is served for any repository, so it states its corpus rather
    # than reading as a fact about the code at hand (here Kotlin).
    filters = _filters(withheld_kinds=frozenset({"unused_internal"}))
    _shown, withheld = filters.split_withheld([_row("src/App.kt", 0.9, kind="unused_internal")])
    summary = build_summary(summary_counts([]), 0, filters, withheld)
    reason = summary["withheld_types"]["unused_internal"]["reason"]
    assert reason.startswith("Measured on TS/Python code:")


def test_serialization_is_the_same_for_rows_and_mappings() -> None:
    row = _ROWS[0]
    as_dict = serialize_finding(row, repository="r")
    assert serialize_finding(SimpleNamespace(**row), repository="r") == as_dict
    assert as_dict["id"] == dead_code_finding_id(row, "r")
    assert as_dict["last_commit_at"] == "2026-01-02T00:00:00+00:00"


def test_serialization_adds_the_last_meaningful_change() -> None:
    gm = SimpleNamespace(significant_commits_json=json.dumps([{"date": "2026-03-01"}]))
    out = serialize_finding(_ROWS[0], {"src/a/one.py": gm}, detail=True)
    assert out["last_meaningful_change"] == "2026-03-01"
    lean = serialize_finding(_ROWS[0], {"src/a/one.py": gm})
    assert not set(DETAIL_FIELDS) & set(lean)
    assert lean.items() <= out.items()
    assert last_meaningful_change(SimpleNamespace(significant_commits_json="not json")) is None
    assert last_meaningful_change(None) is None


def test_build_tiers_bands_sorts_and_reports_overflow() -> None:
    serialized = [serialize_finding(r) for r in _ROWS]
    dropped: list[tuple[str, int]] = []
    tiers = build_tiers(serialized, 2, None, on_overflow=lambda n, b: dropped.append((n, len(b))))

    assert list(tiers) == ["high", "medium", "low"]
    high = tiers["high"]
    assert [f["file_path"] for f in high["findings"]] == ["src/a/two.py", "src/b/five.py"]
    assert (high["count"], high["lines"], high["truncated"]) == (3, 53, True)
    assert dropped == [("high", 1)]
    assert build_tiers(serialized, 2, "low")["low"]["count"] == 1
    assert list(build_tiers(serialized, 2, "medium")) == ["medium"]


def test_single_repo_and_workspace_tiering_have_the_same_shape() -> None:
    # The single-repo path serializes ORM-like rows; the workspace path merges
    # repos, tags each finding with its repo and arrives in a different order.
    single = build_tiers([serialize_finding(SimpleNamespace(**r)) for r in _ROWS], 2, None)
    merged = []
    for r in reversed(_ROWS):
        item = serialize_finding(r)
        item["repo"] = "default"
        merged.append(item)
    workspace = build_tiers(merged, 2, None)

    for tier in workspace.values():
        for f in tier["findings"]:
            f.pop("repo")
    # Equal-score ties keep their input order; this fixture has none.
    assert workspace == single


def test_rollups_group_and_order_by_lines() -> None:
    assert rollup_by_directory(_ROWS)[0] == {
        "directory": "src/b",
        "count": 2,
        "lines": 50,
        "safe_count": 1,
    }
    owners = {o["owner"]: o["count"] for o in rollup_by_owner(_ROWS)}
    assert owners == {"Ada": 3, "Grace": 1, "unowned": 1}


def test_a_root_level_file_groups_under_the_root_directory() -> None:
    rows = [{"file_path": "deploy.py", "lines": 3}, {"file_path": "src/a.py", "lines": 2}]
    assert [g["directory"] for g in rollup_by_directory(rows)] == [".", "src"]


def test_compute_impact_counts_safe_lines_shown() -> None:
    tiers = build_tiers([serialize_finding(r) for r in _ROWS], 25, None)
    impact = compute_impact(tiers)
    assert impact["total_lines_reclaimable"] == 73
    assert impact["safe_lines_reclaimable"] == 53
    assert compute_impact({})["recommendation"] == "No dead code found matching your filters."


class _Lookup:
    def has_cross_repo_consumers(self, repo_alias: str, file_path: str) -> list[dict]:
        return [{"repo": "web"}] if file_path == "src/a/one.py" else []

    def get_repos_depending_on(self, repo_alias: str) -> list[str]:
        return ["mobile"]

    def get_package_consumers(self, repo_alias: str) -> list[dict]:
        return [{"source_repo": "mobile", "target_manifest": "src/b/package.json"}]

    def get_contract_links_as_provider(self, repo_alias: str, file_path: str) -> list[dict]:
        return [{"consumer_repo": "web"}] if file_path == "src/a/two.py" else []


def _served(rows: list, lookup=None, alias: str | None = "api") -> list[dict]:
    return [serialize_finding(f) for f in serve_findings(rows, lookup or _Lookup(), alias)]


def test_only_a_contract_link_lowers_confidence() -> None:
    by_path = {f["file_path"]: f for f in _served(_ROWS)}
    # Contract provider: cut to 30%, the consumer named.
    assert by_path["src/a/two.py"]["confidence"] == 0.28
    assert "consumed by: web." in by_path["src/a/two.py"]["cross_repo_note"]
    # Co-change partners and package dependents keep the confidence.
    assert by_path["src/a/one.py"]["confidence"] == 0.9
    assert "changes together with 1 file(s) in web" in by_path["src/a/one.py"]["cross_repo_note"]
    assert by_path["src/b/five.py"]["confidence"] == 0.9
    assert "mobile may consume this export." in by_path["src/b/five.py"]["cross_repo_note"]
    # A finding another repo may consume is never safe to delete.
    assert not any(f["safe_to_delete"] for f in by_path.values())


def test_an_export_outside_every_package_link_keeps_its_safety() -> None:
    # A dependent repo cannot import a file its package link does not reach.
    lone = _served([_row("src/c/six.py", 0.9)])
    assert "cross_repo_note" not in lone[0]
    assert lone[0]["confidence"] == 0.9
    assert lone[0]["safe_to_delete"]


class _ReachedLookup(_Lookup):
    """A package link that recorded which files the dependent's imports reach."""

    def get_package_consumers(self, repo_alias: str) -> list[dict]:
        return [
            {
                "source_repo": "mobile",
                "target_manifest": "src/b/package.json",
                "reached_files": frozenset({"src/b/index.ts", "src/b/five.py"}),
            }
        ]


def test_a_recorded_reach_decides_which_exports_lose_safety() -> None:
    reached, inside_but_unreached = _served(
        [_row("src/b/five.py", 0.9), _row("src/b/internal.py", 0.9)], _ReachedLookup()
    )
    assert "mobile may consume this export." in reached["cross_repo_note"]
    assert not reached["safe_to_delete"]
    # Inside the package directory, but no import of the dependent reaches it.
    assert "cross_repo_note" not in inside_but_unreached
    assert inside_but_unreached["safe_to_delete"]


class _ContractOnlyLookup(_Lookup):
    """A provider repo nothing depends on as a package, e.g. an HTTP backend."""

    def get_repos_depending_on(self, repo_alias: str) -> list[str]:
        return []

    def get_package_consumers(self, repo_alias: str) -> list[dict]:
        return []


def test_a_contract_link_cuts_every_kind_without_package_dependents() -> None:
    rows = [
        _row("src/a/two.py", 0.9, kind="unreachable_file"),
        _row("src/a/two.py", 0.95),
        _row("src/c/six.py", 0.9, kind="unreachable_file"),
    ]
    file_row, export_row, untouched = _served(rows, _ContractOnlyLookup())
    assert file_row["confidence"] == 0.27
    assert file_row["cross_repo_note"].startswith("This file may be consumed by: web.")
    assert export_row["cross_repo_note"].startswith("This export may be consumed by: web.")
    assert not file_row["safe_to_delete"] and not export_row["safe_to_delete"]
    assert untouched["confidence"] == 0.9 and "cross_repo_note" not in untouched


def test_a_same_repo_contract_link_is_not_a_cross_repo_consumer() -> None:
    class _SelfLinked(_ContractOnlyLookup):
        def get_contract_links_as_provider(self, repo_alias: str, file_path: str) -> list[dict]:
            return [{"consumer_repo": repo_alias}]

    assert cross_repo_cut(_SelfLinked(), "api", "src/a/two.py", "unreachable_file") is None


class _UnscopedLookup(_Lookup):
    def get_package_consumers(self, repo_alias: str) -> list[dict]:
        return [{"source_repo": "mobile", "target_manifest": ""}]


def test_a_package_link_with_no_manifest_names_its_dependent() -> None:
    # Unknown package scope is not evidence the file sits outside it.
    lone = _served([_row("src/c/six.py", 0.9)], _UnscopedLookup())
    assert "mobile may consume this export." in lone[0]["cross_repo_note"]


def test_cut_findings_are_tiered_by_their_lowered_confidence() -> None:
    tiers = build_tiers(_served(_ROWS), 25, None)
    for name, block in tiers.items():
        for f in block["findings"]:
            assert f["confidence"] >= TIER_FLOORS[name]
    assert "src/a/two.py" in {f["file_path"] for f in tiers["low"]["findings"]}


def test_the_floor_and_safe_only_read_the_cut_confidence() -> None:
    # 0.95 * 0.3 = 0.28: below the default floor once cut, so not listed.
    kept = serve_findings(_ROWS, _Lookup(), "api", _filters(min_confidence=LIST_FLOOR))
    assert all(f.confidence >= LIST_FLOOR for f in kept)
    assert "src/a/two.py" not in {f.file_path for f in kept}
    assert serve_findings(_ROWS, _Lookup(), "api", _filters(safe_only=True)) == []


def test_serve_findings_without_data_or_alias_changes_nothing() -> None:
    plain = [serialize_finding(r) for r in _ROWS]
    assert _served(_ROWS, lookup=None, alias=None) == plain
    assert [serialize_finding(f) for f in serve_findings(_ROWS, None, "api")] == plain


def test_recommendation_never_points_at_an_empty_tier() -> None:
    def advice(rows: list[dict], tier: str | None = None) -> str:
        tiers = build_tiers([serialize_finding(r) for r in rows], 25, tier)
        return compute_impact(tiers)["recommendation"]

    assert advice(_ROWS).startswith("Start with the 'high' tier")
    assert advice(_ROWS, "medium").startswith("Nothing in the 'medium' tier is safe")
    assert advice([_row("src/x.py", 0.5)]).startswith("Nothing in the 'medium' tier is safe")
    assert advice([_row("src/x.py", 0.1)]).startswith("Only 'low' tier findings")


def test_an_empty_list_with_more_to_look_at_is_no_all_clear() -> None:
    empty = build_tiers([], 25, None)
    assert compute_impact(empty)["recommendation"].startswith("No dead code found")
    assert compute_impact(empty, 3)["recommendation"] == (
        "Nothing sure enough to list matches your filters. "
        "3 less certain, for review: min_confidence=0.4."
    )


def test_merged_per_repo_counts_equal_counting_everything_at_once() -> None:
    parts = [summary_counts(_ROWS[:2]), summary_counts([]), summary_counts(_ROWS[2:])]
    merged = merge_summary_counts(parts)
    whole = summary_counts(_ROWS)
    assert merged == whole
    assert list(merged["by_kind"]) == list(whole["by_kind"])


def test_summary_safe_counts_drop_what_the_cross_repo_cut_withdraws() -> None:
    plain = summary_counts(_ROWS)
    served = serve_findings(_ROWS, _Lookup(), "api")
    cut = summary_counts(served)
    assert cut["safe_to_delete_count"] == sum(f["safe_to_delete"] for f in _served(_ROWS))
    assert cut["safe_to_delete_count"] <= plain["safe_to_delete_count"]
    # What the cut takes off the list is still counted, as needing a look.
    assert cut["total_findings"] < plain["total_findings"]
    assert (
        cut["total_findings"] + cut["need_a_look"]
        == plain["total_findings"] + plain["need_a_look"]
        == len(_ROWS)
    )


def test_the_cut_never_makes_a_finding_safe() -> None:
    rows = [*_ROWS, _row("src/a/one.py", 0.9, safe_to_delete=False)]
    for served in serve_findings(rows, _Lookup(), "api"):
        assert served.confidence <= served.row["confidence"]
        assert not is_safe(served) or is_safe(served.row)


def test_coverage_line_names_what_no_pass_judges() -> None:
    from repowise.core.analysis.dead_code.serving import coverage_line

    line = coverage_line({"rust": 3}, private_listed=False, private_opt_in="--include-internals")
    assert line == (
        "Judged for Rust: unreachable files, unused exports, zombie packages. "
        "Not judged: methods, fields, constants, type aliases, "
        "items in files declared with `mod` and exports of entry-point files; "
        "other private symbols unless --include-internals (never Rust)."
    )
    # A surface that never lists private symbols offers no switch for them.
    withheld = coverage_line({"rust": 3}, private_listed=False, private_opt_in=None)
    assert withheld is not None
    assert withheld.endswith("; other private symbols are withheld.")
    # TS/JS judge top-level constants as exports; the qualifier names the rest.
    mixed = coverage_line(
        {"typescript": 9, "python": 4}, private_listed=True, private_opt_in="--include-internals"
    )
    assert mixed is not None
    assert mixed.endswith(
        "Not judged: methods, fields, constants (Python), type aliases (TypeScript) "
        "and exports of entry-point files."
    )
    assert "private" not in mixed
    # C# methods have a pass of their own.
    csharp = coverage_line({"csharp": 9, "go": 4}, private_listed=True, private_opt_in=None)
    assert csharp is not None
    assert "zombie packages, C# methods (private ones too, no Unity code). Not judged: methods (Go)," in csharp


def test_coverage_line_names_type_aliases_where_the_parser_reads_them() -> None:
    from repowise.core.analysis.dead_code import serving

    for lang in ("dart", "pascal"):  # Pascal's aliases are told apart after the node type.
        line = serving.coverage_line({lang: 2}, private_listed=True, private_opt_in=None)
        assert line is not None and "type aliases" in line
    java = serving.coverage_line({"java": 2}, private_listed=True, private_opt_in=None)
    assert java is not None
    assert "interfaces" in java and "type aliases" not in java and "`mod`" not in java


def test_coverage_line_skips_languages_that_make_no_claim() -> None:
    from repowise.core.analysis.dead_code.serving import coverage_line

    # Data, shell, single-file components and Razor: no claim either way.
    assert coverage_line(
        {"yaml": 1, "shell": 2, "vue": 3, "razor": 4}, private_listed=False, private_opt_in=None
    ) is None
    many = coverage_line(
        {"python": 6, "go": 5, "java": 4, "ruby": 3, "php": 2, "toml": 1},
        private_listed=True,
        private_opt_in=None,
    )
    assert many is not None
    assert many.startswith("Judged for Python, Go, Java, Ruby and 1 more:")


def test_exempt_languages_are_named_not_judged_with_their_file_count() -> None:
    from repowise.core.analysis.dead_code.constants import _EXEMPT_LANGUAGE_UNITS
    from repowise.core.analysis.dead_code.serving import (
        NOT_JUDGED_LANGUAGES,
        coverage_line,
        judged_split,
        not_judged_line,
    )
    from repowise.core.ingestion.languages.registry import REGISTRY

    # Read from the registry's exemption, not a list kept here.
    assert REGISTRY.dead_code_exempt_languages() & REGISTRY.code_languages() == NOT_JUDGED_LANGUAGES
    exempt = sorted(NOT_JUDGED_LANGUAGES)[0]
    assert judged_split({exempt: 118, "yaml": 4}) == ([], {exempt: 118})
    only = coverage_line({exempt: 118}, private_listed=False, private_opt_in=None)
    assert only == not_judged_line({exempt: 118})
    assert only is not None and only.startswith("Not judged for ") and "(118 files" in only
    if exempt in _EXEMPT_LANGUAGE_UNITS:
        unit, confidence = _EXEMPT_LANGUAGE_UNITS[exempt]
        assert f"apart from unreachable {unit} at confidence {confidence:g}" in only
    # A mixed repo: what was judged, then what was not.
    mixed = coverage_line({"java": 40, exempt: 1}, private_listed=False, private_opt_in=None)
    assert mixed is not None
    assert mixed.startswith("Judged for Java:") and "(1 file" in mixed and "Not judged for" in mixed


def test_a_unit_below_the_stored_floor_says_so(monkeypatch) -> None:
    from repowise.core.analysis.dead_code import serving

    monkeypatch.setattr(serving, "_EXEMPT_LANGUAGE_UNITS", {"cobol": ("paragraphs", 0.3)})
    assert serving.not_judged_text({"cobol": 2}) == (
        "COBOL (2 files, apart from unreachable paragraphs at confidence 0.3, "
        "below what the index stores)"
    )
    monkeypatch.setattr(serving, "_EXEMPT_LANGUAGE_UNITS", {"cobol": ("paragraphs", 0.6)})
    assert serving.not_judged_text({"cobol": 1}) == (
        "COBOL (1 file, apart from unreachable paragraphs at confidence 0.6)"
    )
    assert serving.not_judged_text({"cobol": 1}, units=False) == "COBOL (1 file)"
    assert serving.not_judged_text({}) is None


def test_every_unit_a_pass_judges_belongs_to_an_exempt_language():
    from repowise.core.analysis.dead_code.constants import (
        _DEAD_CODE_EXEMPT_LANGUAGES,
        _EXEMPT_LANGUAGE_UNITS,
    )

    assert set(_EXEMPT_LANGUAGE_UNITS) <= _DEAD_CODE_EXEMPT_LANGUAGES


def test_production_language_counts_reads_the_stored_origin_before_the_path():
    from repowise.core.analysis.dead_code.serving import production_language_counts

    rows = [
        ("src/a.py", "python"),
        ("src/b.py", "python"),
        ("src/c.ts", "typescript"),
        ("tests/test_a.py", "python"),
        ("src/gen.py", "python"),
        ("README.md", None),
    ]
    origins = {"src/gen.py": "generated", "tests/test_a.py": None}
    out = production_language_counts(rows, origins)
    assert out == {"python": 2, "typescript": 1}
    assert list(out) == ["python", "typescript"]


def test_coverage_line_says_java_methods_were_judged_only_when_they_were() -> None:
    from repowise.core.analysis.dead_code.serving import coverage_line

    usual = coverage_line({"java": 3}, private_listed=False, private_opt_in=None)
    asked = coverage_line({"java": 3}, private_listed=False, private_opt_in=None, java_methods=True)
    assert usual is not None and asked is not None
    assert "Not judged: methods" in usual and "Java methods" not in usual
    assert "Java methods. Not judged: " in asked and "Not judged: methods" not in asked
