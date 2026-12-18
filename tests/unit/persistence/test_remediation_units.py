"""Remediation units over a real (in-memory) store: each source, the origin
filter, the selling gate and its precision bar, stable ids, marks and a
document that validates.

The Fix-first queue and the advisory tiers are stubbed at their readers (both
build from many tables this test does not need); every other source reads
seeded rows.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.analysis.security.paths import is_provider_key
from repowise.core.analysis.security.patterns import SECRET_KINDS
from repowise.core.persistence.models import (
    DeadCodeFinding,
    GitMetadata,
    HealthFileMetric,
    HealthFinding,
    PerformanceOpportunity,
    RefactoringOpportunity,
    RefactoringSuggestion,
    SecurityFinding,
)
from repowise.core.report.model import ReportContext
from repowise.core.report.remediation.finding_precision import (
    FAMILIES,
    FindingPrecision,
    family_of,
    load_finding_precision,
)
from repowise.core.report.remediation.model import unit_id, validate
from repowise.core.report.remediation.units import (
    _Collector,
    _SizeAll,
    _test_gap_rows,
    collect_units,
    semver_distance,
    size,
)
from tests.unit.persistence.helpers import insert_repo

FIXTURE = Path(__file__).parents[2] / "fixtures" / "remediation" / "document_v1.json"

_ORIGINS = {
    "src/core.py": "production",
    "src/settings.py": "production",
    "src/dead.py": "production",
    "src/legacy/Old.java": "production",
    "src/pay_a.py": "production",
    "src/pay_b.py": "production",
    "src/pay_c.py": "production",
    "scripts/tool.py": "tooling",
    "tests/test_x.py": "test",
}

_PAYMENTS = ("src/core.py", "src/settings.py", "src/pay_a.py", "src/pay_b.py", "src/pay_c.py")


def _perf_row(rid: str, oid: str, path: str, *, measured: bool) -> PerformanceOpportunity:
    return PerformanceOpportunity(
        repository_id=rid,
        opportunity_id=oid,
        status="open",
        execution_context="production",
        biomarker_type="io_in_loop",
        file_path=path,
        affected_call_sites_total=3,
        details_json=json.dumps({"facets": {"measured": measured}}),
    )


async def _seed(session) -> str:
    repo = await insert_repo(session, name="shop")
    rid = repo.id
    session.add_all(
        HealthFileMetric(
            repository_id=rid,
            file_path=p,
            code_origin=o,
            score=3.0,
            nloc=120,
            max_ccn=30,
            is_test=o == "test",
        )
        for p, o in _ORIGINS.items()
    )
    # One person holds every production file of the critical component; the
    # test file's other owner must not lift its bus factor.
    session.add_all(
        GitMetadata(
            repository_id=rid,
            file_path=p,
            primary_owner_name=o,
            primary_owner_email=f"{o}@example.com",
        )
        for p, o in [*((p, "alice") for p in _PAYMENTS), ("tests/test_x.py", "bob")]
    )
    key = 'KEY = "AKIA1234ABCD5678EFGH"'
    session.add_all(
        [
            # A provider key sells in any origin; history marks it.
            SecurityFinding(
                repository_id=rid,
                file_path="scripts/tool.py",
                kind="aws_access_key",
                severity="high",
                snippet=key,
                line_number=3,
                commit_sha="",
            ),
            SecurityFinding(
                repository_id=rid,
                file_path="scripts/tool.py",
                kind="aws_access_key",
                severity="high",
                snippet=key,
                line_number=3,
                commit_sha="a" * 40,
            ),
            # A provider key in a README comment is still a live credential.
            SecurityFinding(
                repository_id=rid,
                file_path="README.md",
                kind="github_token",
                severity="high",
                snippet="# ghp_****",
                line_number=2,
                commit_sha="",
            ),
            SecurityFinding(
                repository_id=rid,
                file_path="src/settings.py",
                kind="hardcoded_password",
                severity="high",
                snippet='PASSWORD = "Sup3rS3cret99"',
                line_number=4,
                commit_sha="",
            ),
            SecurityFinding(
                repository_id=rid,
                file_path="src/core.py",
                kind="eval_call",
                severity="high",
                snippet="eval(x)",
                line_number=7,
                commit_sha="",
            ),
            SecurityFinding(
                repository_id=rid,
                file_path="tests/test_x.py",
                kind="eval_call",
                severity="high",
                snippet="eval(y)",
                line_number=2,
                commit_sha="",
            ),
            DeadCodeFinding(
                repository_id=rid,
                kind="unused_export",
                file_path="src/dead.py",
                symbol_name="old",
                lines=12,
                confidence=0.9,
                safe_to_delete=True,
            ),
            DeadCodeFinding(
                repository_id=rid,
                kind="unused_export",
                file_path="src/dead.py",
                symbol_name="maybe",
                lines=5,
                confidence=0.5,
            ),
            DeadCodeFinding(
                repository_id=rid,
                kind="unreachable_file",
                file_path="src/legacy/Old.java",
                lines=80,
                confidence=0.9,
            ),
            DeadCodeFinding(
                repository_id=rid,
                kind="unused_export",
                file_path="scripts/tool.py",
                symbol_name="helper",
                lines=5,
                confidence=0.9,
                safe_to_delete=True,
            ),
            HealthFinding(
                repository_id=rid,
                file_path="src/core.py",
                biomarker_type="complex_method",
                severity="high",
                function_name="run",
                public_id="hf_run",
            ),
            HealthFinding(
                repository_id=rid,
                file_path="src/core.py",
                biomarker_type="god_class",
                severity="high",
                function_name=None,
                public_id="hf_god",
            ),
            HealthFinding(
                repository_id=rid,
                file_path="src/core.py",
                biomarker_type="untested_complexity",
                severity="high",
                function_name="run",
                public_id="hf_crap",
                line_start=10,
                line_end=60,
                details_json=json.dumps({"ccn": 25, "crap": 120, "coverage_basis": "measured"}),
            ),
            HealthFinding(
                repository_id=rid,
                file_path="src/settings.py",
                biomarker_type="untested_complexity",
                severity="medium",
                function_name="load",
                public_id="hf_none",
                details_json=json.dumps(
                    {"ccn": 8, "coverage_basis": "tier", "coverage_tier": "none"}
                ),
            ),
            # CCN alone keeps CRAP over the bar: the finding asks for a refactor.
            HealthFinding(
                repository_id=rid,
                file_path="src/pay_a.py",
                biomarker_type="untested_complexity",
                severity="high",
                function_name="route",
                public_id="hf_refactor",
                details_json=json.dumps(
                    {"ccn": 35, "coverage_basis": "measured", "action": "refactor"}
                ),
            ),
            HealthFinding(
                repository_id=rid,
                file_path="tests/test_x.py",
                biomarker_type="untested_complexity",
                severity="high",
                function_name="t",
                public_id="hf_test",
                details_json=json.dumps({"ccn": 25, "coverage_basis": "measured"}),
            ),
            RefactoringOpportunity(
                repository_id=rid,
                opportunity_id="refop_java",
                file_path="src/legacy/Old.java",
                lead_biomarker="complex_method",
                lead_refactoring_type="extract_method",
                confidence="high",
                step_count=3,
                judgment_steps=0,
            ),
            RefactoringSuggestion(
                repository_id=rid,
                refactoring_type="split_file",
                file_path="src/core.py",
                target_symbol="",
                confidence="high",
                public_id="refac_split",
                line_start=1,
                line_end=400,
                plan_json=json.dumps({"steps": [{}, {}]}),
            ),
            _perf_row(rid, "perf_measured", "src/core.py", measured=True),
            HealthFinding(
                repository_id=rid,
                file_path="src/core.py",
                biomarker_type="io_in_loop",
                severity="medium",
                dimension="performance",
                opportunity_id="perf_measured",
            ),
            _perf_row(rid, "perf_static", "src/settings.py", measured=False),
        ]
    )
    await session.commit()
    return rid


def _fix(
    fid: str,
    kind: str,
    path: str,
    *,
    tier: str = "now",
    findings=(),
    opp=None,
    plans=(),
    steps=("Extract the loop body",),
    level: str = "high",
    lines: int | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=fid,
        kind=kind,
        tier=tier,
        title=f"Work on {path}",
        target=SimpleNamespace(file_path=path, symbol="run", line_start=10, line_end=69),
        source=SimpleNamespace(
            opportunity_id=opp, plan_ids=tuple(plans), finding_ids=tuple(findings)
        ),
        action=SimpleNamespace(
            steps=tuple(SimpleNamespace(text=s) for s in steps), summary="Do it"
        ),
        confidence=SimpleNamespace(level=level),
        effort=SimpleNamespace(lines=lines),
    )


_QUEUE = SimpleNamespace(
    items=(
        _fix("fix1_run", "finding", "src/core.py", findings=("hf_run",), lines=48),
        _fix("fix1_god", "finding", "src/core.py", findings=("hf_god",)),
        _fix("fix1_tool", "finding", "scripts/tool.py", findings=("hf_run",)),
        _fix("fix1_later", "finding", "src/core.py", tier="later", findings=("hf_run",)),
        _fix("fix1_java", "refactor", "src/legacy/Old.java", opp="refop_java"),
        _fix("fix1_perf", "perf_fix", "src/core.py", opp="perf_measured"),
        _fix("fix1_static", "perf_fix", "src/settings.py", opp="perf_static"),
        _fix(
            "fix1_inv", "perf_fix", "src/core.py", tier="investigate", opp="perf_measured", steps=()
        ),
    )
)


def _advisory(package: str, aid: str, tier: str, fix: str | None, sites=()) -> SimpleNamespace:
    return SimpleNamespace(
        ecosystem="pypi",
        package=package,
        advisory=SimpleNamespace(id=aid, affects=lambda _eco, _version: None),
        shown_tier=tier,
        fix=fix,
        version="1.2.0",
        called=tier == "package_called",
        sites=lambda: list(sites),
    )


_ADVISORIES = [
    _advisory("requests", "GHSA-1", "package_called", "2.32.0", ("src/core.py:5",)),
    _advisory("requests", "GHSA-2", "imported", "2.31.0"),
    _advisory("pyyaml", "GHSA-3", "unknown", "6.0"),
]


@pytest.fixture
async def ctx(async_session, tmp_path, monkeypatch):
    from repowise.core.components.catalog import Component
    from repowise.core.inventory import advisory_tiers
    from repowise.core.persistence.crud.analysis import fix_first

    async def queue(*_a, **_k):
        return _QUEUE

    async def tiers(*_a, **_k):
        return list(_ADVISORIES)

    monkeypatch.setattr(fix_first, "load_fix_first", queue)
    monkeypatch.setattr(advisory_tiers, "tier_advisories", tiers)
    rid = await _seed(async_session)
    report = ReportContext(async_session, rid, tmp_path)
    files = {"payments": [*_PAYMENTS, "tests/test_x.py"]}
    report._cache["components"] = SimpleNamespace(
        resolved=SimpleNamespace(
            components=[Component(name="payments", criticality="high", paths=("src/**",))],
            files=files,
            unassigned=[],
        )
    )
    return report


def _custom(tmp_path: Path, rows: str) -> object:
    base = load_finding_precision().rows
    path = tmp_path / "finding_precision.yaml"
    path.write_text(
        "version: 1\nbar: {precision: 0.95, n: 50}\nrows:\n"
        + rows
        + "".join(f"  - {json.dumps(r, default=str)}\n" for r in base),
        encoding="utf-8",
    )
    return load_finding_precision(path)


def keys_sized() -> FindingPrecision:
    """The default table with provider keys sized, for tests of what a secret unit is."""
    table = load_finding_precision()
    for row in table.rows:
        if row["layer"] == "security" and is_provider_key(row["kind"]):
            row.update(verdict="sized", source="policy", precision=None, n=None)
    return table


def _by(units: list[dict]) -> dict[tuple[str, str], dict]:
    return {(u["theme"], u["kind"]): u for u in units}


async def test_each_source_sells_what_the_table_clears(ctx) -> None:
    units, obs = await collect_units(ctx, keys_sized())
    by = _by(units)
    counts = obs["counts"]

    secret = by[("security", "aws_access_key")]
    assert secret["locations"][0]["path"] == "scripts/tool.py"  # tooling, still sold
    assert secret["facts"]["extra"]["secrets"] == 1
    assert secret["facts"]["extra"]["in_history"] is True
    assert counts["security:hardcoded_password:below_bar"] == 1
    assert counts["security:eval_call:below_bar"] == 1  # the test file's is out of scope

    upgrade = by[("dependencies", "upgrade")]
    assert upgrade["facts"]["extra"]["target"] == "2.32.0"
    assert upgrade["facts"]["extra"]["advisories"] == ["GHSA-1", "GHSA-2"]
    assert upgrade["facts"]["extra"]["semver_distance"] == "major"
    assert upgrade["component"] == "payments"
    assert counts["dependencies:unknown:unaudited"] == 1

    complexity = [u for u in units if u["theme"] == "complexity"]
    # Sized from Fix first's own count, not the target's 60-line span.
    assert [u["size"] for u in complexity if u["facts"]["lines_touched"] == 48] == [
        size("lines_touched", 48)
    ]
    assert {(u["kind"], u["locations"][0]["path"]) for u in complexity} == {
        ("complex_method", "src/core.py"),
        ("complex_method", "src/legacy/Old.java"),
    }
    java = next(u for u in complexity if u["locations"][0]["path"].endswith(".java"))
    assert java["plan"] is None  # Java plans stay observations (D4)
    assert counts["complexity:plan:extract_method:below_bar"] == 1
    assert counts["complexity:god_class:unaudited"] == 1

    perf = by[("performance", "io_in_loop")]
    assert perf["basis"] == "measured" and perf["facts"]["extra"]["call_sites"] == 3
    assert counts["performance:io_in_loop:below_bar"] == 1  # the static cause
    assert counts["performance:io_in_loop:no_next_step"] == 1  # investigate

    assert counts["structure:split_file:unaudited"] == 1
    assert counts["dead-code:unused_export:unaudited"] == 1
    assert counts["dead-code:unreachable_file:below_bar"] == 1

    crap = by[("tests", "untested_complexity")]
    assert crap["layer"] == "coverage" and crap["size"] == size("basis_paths", 20)
    assert counts["tests:untested_complexity:unaudited"] == 1

    assert {u["kind"] for u in units if u["theme"] == "knowledge"} == {
        "bus_factor_1",
        "no_active_owner",
    }
    # Both kinds hold for the component, so neither unit claims an active owner.
    assert all(u["facts"]["owner_active"] is False for u in units if u["theme"] == "knowledge")
    assert obs["items"] == []
    assert all(u["status"] == "open" for u in units)


async def test_a_provider_key_is_an_observation_by_default(ctx) -> None:
    units, obs = await collect_units(ctx, load_finding_precision(), include_observations=True)
    assert not [u for u in units if u["theme"] == "security"]
    keys = {i["kind"] for i in obs["items"] if i["theme"] == "security"}
    assert {"aws_access_key", "github_token"} <= keys


async def test_non_production_code_never_becomes_a_unit(ctx) -> None:
    # The first row of a cell wins, so these replace the audited Java and Python rows.
    finding_precision = _custom(
        ctx.repo_root,
        "".join(
            f"  - {{layer: dead_code, kind: {k}, family: {f}, verdict: sized, source: measured}}\n"
            for k in ("unused_export", "unreachable_file")
            for f in ("java", "python")
        ),
    )
    units, _ = await collect_units(ctx, finding_precision)
    paths = {loc["path"] for u in units if u["theme"] != "security" for loc in u["locations"]}
    assert not paths & {"scripts/tool.py", "tests/test_x.py"}
    dead = {u["locations"][0]["path"]: u for u in units if u["theme"] == "dead-code"}
    # High tier only: ``maybe`` (0.5) is out; Java still sells here because this table says so.
    assert set(dead) == {"src/dead.py", "src/legacy/Old.java"}
    assert dead["src/dead.py"]["safe_to_delete"] is True
    assert dead["src/dead.py"]["title"].startswith("Delete ")
    assert dead["src/legacy/Old.java"]["title"].startswith("Verify, then delete")


async def test_a_cleared_plan_type_attaches_its_plan(ctx) -> None:
    finding_precision = _custom(
        ctx.repo_root,
        "  - {layer: refactoring, kind: split_file, family: python, verdict: sized, "
        "precision: 0.97, n: 80, source: audit 2026-12, date: 2026-12-20}\n",
    )
    units, _ = await collect_units(ctx, finding_precision)
    split = _by(units)[("structure", "split_file")]
    assert split["plan"]["plan_id"] == "refac_split"
    assert split["plan"]["command"] == "repowise health --plan refac_split"
    assert split["size"]["driver"] == "lines_touched" and split["size"]["value"] == 400
    used = finding_precision.summary()["rows_used"]
    assert any(r["kind"] == "split_file" and r["applied"] == "sized" for r in used)


@pytest.mark.parametrize(
    ("precision", "n", "verdict", "reason"),
    [
        (0.97, 80, "sized", "audited"),
        (0.97, 40, "observation", "below_bar"),
        (0.94, 500, "observation", "below_bar"),
        (0.95, 50, "sized", "audited"),
    ],
)
def test_the_precision_bar_is_applied_from_the_numbers(tmp_path, precision, n, verdict, reason):
    finding_precision = _custom(
        tmp_path,
        f"  - {{layer: dead_code, kind: unused_export, family: python, "
        f"verdict: sized, precision: {precision}, n: {n}, source: audit}}\n",
    )
    assert finding_precision.verdict("dead_code", "unused_export", "python") == (verdict, reason)
    assert finding_precision.verdict("dead_code", "unused_export", "java") == ("observation", "below_bar")


def _under_bar_but_sized(rows: list[dict], bar: dict) -> list[dict]:
    """Rows that carry numbers under *bar* and still say ``sized``."""
    return [
        r
        for r in rows
        if r["verdict"] == "sized"
        and (r.get("precision") is not None or r.get("n") is not None)
        and not ((r.get("precision") or 0) >= bar["precision"] and (r.get("n") or 0) >= bar["n"])
    ]


def test_no_row_of_the_bundled_table_is_sized_under_the_bar() -> None:
    table = load_finding_precision()
    assert table.bar == {"precision": 0.95, "n": 50}
    assert _under_bar_but_sized(table.rows, table.bar) == []
    short = {"layer": "x", "kind": "y", "family": "go", "verdict": "sized"}
    assert _under_bar_but_sized([{**short, "precision": 1.0, "n": 49}], table.bar)
    assert _under_bar_but_sized([{**short, "precision": 0.9, "n": 500}], table.bar)
    assert _under_bar_but_sized([{**short, "precision": 1.0}], table.bar)
    assert not _under_bar_but_sized([{**short, "precision": 0.95, "n": 50}], table.bar)


def test_every_bundled_row_names_its_evidence_once() -> None:
    table = load_finding_precision()
    cells = [(r["layer"], r["kind"], r["family"]) for r in table.rows]
    assert len(cells) == len(set(cells))  # a second row for a cell would never be read
    assert {r["family"] for r in table.rows} <= {*FAMILIES, "*"}
    for row in table.rows:
        audited = str(row["source"]).startswith("audit")
        assert audited == ("precision" in row) == ("n" in row), row
        if audited or row["verdict"] == "sized":
            assert row.get("date"), row


def test_every_provider_key_kind_is_read_as_the_audited_cell() -> None:
    table = load_finding_precision()
    read = {
        k for k in SECRET_KINDS if table.verdict("security", k, "python")[1] == "below_bar"
    } - {"hardcoded_secret", "hardcoded_password"}
    assert read == {k for k in SECRET_KINDS if is_provider_key(k)}


def test_audited_cells_decide_what_is_sized() -> None:
    table = load_finding_precision()
    below, audited = ("observation", "below_bar"), ("sized", "audited")
    for language in ("java", "csharp", "python", "go"):
        assert table.verdict("health", "complex_method", language) == audited
    for language in ("typescript", "apex", "cobol", "kotlin"):
        assert table.verdict("health", "complex_method", language) == below
    # A language nobody sampled borrows no number from a relative.
    for language in ("scala", "vbnet", "rust"):
        assert table.verdict("health", "complex_method", language) == ("observation", "unaudited")
    assert table.verdict("advisories", "imported", "npm") == audited
    assert table.verdict("advisories", "imported", "maven") == below
    assert table.verdict("advisories", "imported", "nuget") == ("observation", "unaudited")
    assert table.verdict("advisories", "unknown", "npm") == ("observation", "unaudited")
    assert table.verdict("dead_code", "unused_export", "java") == below
    assert table.verdict("refactoring", "extract_method", "csharp") == below


def test_a_sell_row_with_no_numbers_needs_a_measured_or_policy_source(tmp_path) -> None:
    finding_precision = _custom(
        tmp_path,
        "  - {layer: security, kind: eval_call, family: '*', verdict: sized, source: benchmark}\n",
    )
    assert finding_precision.verdict("security", "eval_call", "python") == (
        "observation",
        "no_audit_numbers",
    )
    assert load_finding_precision().verdict("nothing", "x", None) == ("observation", "no_row")


def test_families_and_sizes() -> None:
    assert [
        family_of(x) for x in ("kotlin", "csharp", "typescript", "cobol", "cpp", "rust", None)
    ] == ["kotlin", "csharp", "js_ts", "cobol", "c_cpp", "other", "other"]
    assert semver_distance("1.2.0", "1.2.5") == "patch"
    assert semver_distance("1.2.0", "1.4") == "minor"
    assert semver_distance("v1.2", "2.0.0") == "major"
    assert semver_distance(None, "2.0") == "unknown"
    assert size("lines_touched", 41)["bucket"] == "M"
    assert size("secrets", 4)["bucket"] == "L"
    # One function's capped basis paths read as M, as the fixture document has them.
    assert size("basis_paths", 20)["bucket"] == "M"


async def test_ids_are_stable_and_observations_list_on_request(ctx) -> None:
    first, _ = await collect_units(ctx, keys_sized())
    second, obs = await collect_units(ctx, keys_sized(), include_observations=True)
    assert [u["id"] for u in first] == [u["id"] for u in second]
    assert len({u["id"] for u in first}) == len(first)
    assert unit_id("shop", "security", "aws_access_key", "scripts/tool.py:aws_access_key") in {
        u["id"] for u in first
    }
    assert sum(obs["counts"].values()) == len(obs["items"])
    assert {"theme", "kind", "reason"} <= set(obs["items"][0])


async def test_a_mark_on_a_unit_reads_back_as_its_status(ctx) -> None:
    from repowise.core.report.first_look.marks import MarkError, mark_item

    units, _ = await collect_units(ctx, keys_sized())
    by = _by(units)
    secret = by[("security", "aws_access_key")]
    finding = next(
        u
        for u in units
        if u["kind"] == "complex_method" and u["locations"][0]["path"] == "src/core.py"
    )

    await mark_item(
        ctx.session,
        ctx.repository_id,
        secret["id"],
        "ack",
        reason="rotated by the platform team",
        repo_root=ctx.repo_root,
    )
    out = await mark_item(
        ctx.session,
        ctx.repository_id,
        finding["id"],
        "false-positive",
        reason="generated dispatch table",
        repo_root=ctx.repo_root,
    )
    assert out["store"] == "health_finding"
    with pytest.raises(MarkError):
        await mark_item(
            ctx.session,
            ctx.repository_id,
            secret["id"],
            "false-positive",
            reason="no",
            repo_root=ctx.repo_root,
        )

    again = {u["id"]: u["status"] for u in (await collect_units(ctx, keys_sized()))[0]}
    assert again[secret["id"]] == "ack"
    assert again[finding["id"]] == "false_positive"


async def test_a_document_built_from_the_units_validates(ctx) -> None:
    units, obs = await collect_units(ctx, load_finding_precision())
    doc = json.loads(FIXTURE.read_text(encoding="utf-8"))
    doc = copy.deepcopy(doc)
    doc.update(
        units=units,
        observations=obs,
        packages=[],
        quick_wins=[],
        roadmap=[],
        finding_precision=load_finding_precision().summary(),
    )
    assert validate(json.loads(json.dumps(doc))) == []


async def test_a_provider_key_dismissal_matches_by_its_matched_line(ctx) -> None:
    from datetime import date

    from repowise.core.analysis.security.dismissals import (
        Dismissal,
        dismissals_path,
        render_dismissals,
    )
    from repowise.core.analysis.security.fingerprint import row_fingerprint

    lines = ["import os", "", 'KEY = "AKIA1234ABCD5678EFGH"']
    (ctx.repo_root / "scripts").mkdir(parents=True)
    (ctx.repo_root / "scripts" / "tool.py").write_text("\n".join(lines), encoding="utf-8")
    finding = {"kind": "aws_access_key", "snippet": 'KEY = "AKIA1234ABCD5678EFGH"', "line": 3}
    entry = Dismissal(
        reason="false_positive",
        kind="aws_access_key",
        path="scripts/tool.py",
        fingerprint=row_fingerprint("scripts/tool.py", finding, lines),
        note="a documented test key",
        dismissed_by="a@example.com",
        dismissed_at=date.today(),
    )
    dismissals_path(ctx.repo_root).parent.mkdir(parents=True, exist_ok=True)
    dismissals_path(ctx.repo_root).write_text(render_dismissals([entry]), encoding="utf-8")
    units, _ = await collect_units(ctx, load_finding_precision())
    assert ("security", "aws_access_key") not in _by(units)


async def test_a_performance_unit_marks_its_cause_and_unfixed_advisories_stay_out(ctx) -> None:
    from repowise.core.report.first_look.marks import mark_item

    _ADVISORIES.append(_advisory("requests", "GHSA-9", "imported", None))
    try:
        units, obs = await collect_units(ctx, load_finding_precision())
    finally:
        _ADVISORIES.pop()
    upgrade = _by(units)[("dependencies", "upgrade")]
    assert upgrade["facts"]["extra"]["advisories"] == ["GHSA-1", "GHSA-2"]
    assert obs["counts"]["dependencies:upgrade:no_fixed_version"] == 1

    perf = _by(units)[("performance", "io_in_loop")]
    out = await mark_item(
        ctx.session,
        ctx.repository_id,
        perf["id"],
        "ack",
        reason="batched upstream",
        repo_root=ctx.repo_root,
    )
    assert out["store"] == "performance"


def test_the_upgrade_target_clears_every_advisory_it_folds() -> None:
    from repowise.core.report.remediation.units import _target

    def affects(ranges):
        def check(_eco, version):
            return any(lo <= tuple(map(int, version.split("."))) < hi for lo, hi in ranges)

        return check

    # A is fixed on two branches (1.2 and 2.2) and B first at 2.1: 2.1 still has A.
    a = SimpleNamespace(
        fix="1.2", advisory=SimpleNamespace(affects=affects([((1, 0), (1, 2)), ((2, 0), (2, 2))]))
    )
    b = SimpleNamespace(fix="2.1", advisory=SimpleNamespace(affects=affects([((1, 0), (2, 1))])))
    assert _target("pypi", [a, b]) is None
    a2 = SimpleNamespace(fix="2.2", advisory=a.advisory)
    assert _target("pypi", [a2, b]) == "2.2"


async def test_triaged_units_stay_listed_and_any_candidate_can_be_marked(ctx) -> None:
    from repowise.core.report.first_look.marks import mark_item

    units, obs = await collect_units(ctx, keys_sized())
    assert _by(units)[("security", "github_token")]["locations"][0]["path"] == "README.md"
    assert obs["counts"]["tests:untested_complexity:calls_for_refactor"] == 1
    crap = _by(units)[("tests", "untested_complexity")]
    await mark_item(
        ctx.session,
        ctx.repository_id,
        crap["id"],
        "ack",
        reason="covered by e2e",
        repo_root=ctx.repo_root,
    )
    again = {u["id"]: u["status"] for u in (await collect_units(ctx, keys_sized()))[0]}
    assert again[crap["id"]] == "ack"
    await mark_item(ctx.session, ctx.repository_id, crap["id"], "done", repo_root=ctx.repo_root)

    # A unit only a custom table sells is still markable, and the mark lands
    # in the dead-code store the repo report reads.
    finding_precision = _custom(
        ctx.repo_root,
        "  - {layer: dead_code, kind: unused_export, family: python, "
        "verdict: sized, source: measured}\n",
    )
    dead = _by((await collect_units(ctx, finding_precision))[0])[("dead-code", "unused_export")]
    out = await mark_item(
        ctx.session,
        ctx.repository_id,
        dead["id"],
        "false-positive",
        reason="loaded by entry point",
        repo_root=None,
    )
    assert out["store"] == "dead_code"
    listed = _by((await collect_units(ctx, finding_precision))[0])[("dead-code", "unused_export")]
    assert listed["status"] == "false_positive"


async def test_a_unit_id_made_under_a_workspace_alias_can_be_marked(ctx) -> None:
    """The report hashes a member's ids with its workspace alias, which no row stores."""
    from repowise.core.report.first_look.marks import mark_item
    from repowise.core.report.model import ReportContext

    (ctx.repo_root / ".repowise-workspace.yaml").write_text(
        "version: 1\nrepos:\n- path: .\n  alias: payments\n", encoding="utf-8"
    )
    member = ReportContext(ctx.session, ctx.repository_id, ctx.repo_root, alias="payments")
    units, _ = await collect_units(member, load_finding_precision())
    unit = next(u for u in units if u["status"] == "open")
    assert unit["repo"] == "payments" != ctx.repo_root.name
    out = await mark_item(
        ctx.session, ctx.repository_id, unit["id"], "ack", reason="known", repo_root=ctx.repo_root
    )
    assert out["id"] == unit["id"]


async def test_the_reads_take_only_what_a_unit_uses(ctx) -> None:
    """On a large index a plan's evidence JSON, and the other findings on a file
    with a test gap, are most of the memory, and no unit reads them."""
    from sqlalchemy import event

    seen: list[str] = []
    engine = ctx.session.get_bind()

    def record(_conn, _cursor, statement, *_rest) -> None:
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        units, _ = await collect_units(ctx, _SizeAll.make())
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert {"structure", "tests"} <= {u["theme"] for u in units}
    structure = [s for s in seen if "refactoring_suggestions.refactoring_type IN" in s]
    assert structure
    assert not [s for s in structure if "evidence_json" in s or "rank_json" in s]
    gaps = [s for s in seen if "FROM health_findings" in s and "details_json" in s]
    # A test gap's own rows, and the rows the Fix-first items name: never a
    # read of every finding on a set of files.
    assert gaps and not [s for s in gaps if "health_findings.file_path IN" in s]


async def test_test_gap_rows_are_the_findings_every_surface_serves(ctx) -> None:
    from repowise.core.persistence.crud.analysis.health.findings import get_health_findings
    from repowise.core.persistence.models import Repository

    repo = await ctx.session.get(Repository, ctx.repository_id)
    repo.settings_json = json.dumps({"exclude_patterns": ["src/skipped/**"]})
    for n, (path, status) in enumerate(
        (
            ("src/skipped/a.py", "open"),
            ("vendor/lib/a.py", "open"),
            ("src/pay_b.py", "acknowledged"),
            ("src/pay_c.py", "resolved"),
        )
    ):
        ctx.session.add(
            HealthFinding(
                repository_id=ctx.repository_id,
                file_path=path,
                biomarker_type="untested_complexity",
                severity="high",
                function_name="f",
                public_id=f"hf_more{n}",
                status=status,
            )
        )
    await ctx.session.flush()
    collector = SimpleNamespace(report=ctx)
    rows = await _test_gap_rows(collector, "untested_complexity")
    served = await get_health_findings(
        ctx.session,
        ctx.repository_id,
        biomarker_type="untested_complexity",
        status="open,acknowledged,false_positive",
    )
    ids = [r.public_id for r in rows]
    # Each row once, in path order, whatever order the ranked read serves.
    assert ids == [
        r.public_id for r in sorted(served, key=lambda r: (r.file_path, r.line_start or 0))
    ]
    assert "hf_more2" in ids
    assert not {"hf_more0", "hf_more3"} & set(ids)


async def test_only_a_provider_key_opens_its_file(ctx, monkeypatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(_Collector, "lines", lambda _self, path: opened.append(path))
    await collect_units(ctx, load_finding_precision())
    assert set(opened) == {"scripts/tool.py", "README.md"}


async def test_a_unit_carries_its_hotspot_and_defect_window_facts(ctx) -> None:
    """The heat map, the unit's value and a sizer's churn multiplier read these."""
    from sqlalchemy import update

    from repowise.core.persistence.models import GitMetadata
    from repowise.core.report.remediation.portfolio import unit_risk_level

    await ctx.session.execute(
        update(GitMetadata)
        .where(GitMetadata.file_path == "src/core.py")
        .values(is_hotspot=True, prior_defect_count=3)
    )
    units, _ = await collect_units(ctx, load_finding_precision())
    unit = next(
        u
        for u in units
        if u["kind"] == "complex_method" and u["locations"][0]["path"] == "src/core.py"
    )
    assert unit["facts"]["hotspot"] is True and unit["facts"]["fix_count_6m"] == 3
    assert unit_risk_level(unit) == "high"


async def test_a_function_unit_carries_its_own_code_lines(ctx) -> None:
    """A sizer sizes the function, not its file: the NLOC its own findings measured."""
    from repowise.core.persistence.models import HealthFinding

    ctx.session.add(
        HealthFinding(
            repository_id=ctx.repository_id,
            file_path="src/core.py",
            biomarker_type="long_method",
            severity="high",
            function_name="run",
            details_json=json.dumps({"nloc": 48, "ccn": 31}),
        )
    )
    await ctx.session.flush()
    units, _ = await collect_units(ctx, load_finding_precision())
    unit = next(
        u
        for u in units
        if u["kind"] == "complex_method" and u["locations"][0]["path"] == "src/core.py"
    )
    assert unit["facts"]["function_nloc"] == 48
    assert unit["facts"]["ccn"] == 31  # the function's, not the file's maximum


async def test_tests_the_file_facts_did_not_walk_are_looked_up(ctx, monkeypatch) -> None:
    """A file the reach walk leaves unreached is untested; a reached one names its tests."""
    from repowise.core.analysis.test_reach import db
    from repowise.core.analysis.test_reach.model import ReachedBy, ReachRow

    async def test_files(*_a):
        return frozenset({"tests/test_x.py"})

    async def reaching(_s, _r, paths, **_k):
        tests = {
            "src/core.py": ["tests/test_x.py", "tests/Startup.cs"],
            "src/settings.py": ["tests/Startup.cs"],
        }
        return {
            p: ReachRow("reached", ReachedBy(tests[p], "import", total=len(tests[p])))
            for p in paths
            if p in tests
        }

    monkeypatch.setattr(db, "cached_test_files", test_files)
    monkeypatch.setattr(db, "any_tests_reaching", reaching)
    units, _ = await collect_units(ctx, load_finding_precision())
    looked = [u for u in units if u["tests"]["basis"] == "graph" and u["locations"]]
    assert looked
    for unit in looked:
        if unit["locations"][0]["path"] == "src/core.py":
            assert unit["tests"]["reaching"] == ["tests/test_x.py"]
            assert unit["tests"]["missing"] is False
        if unit["locations"][0]["path"] == "src/settings.py":
            # A test project's bootstrap reaches the file but tests nothing.
            assert unit["tests"]["reaching"] == [] and unit["tests"]["missing"] is True
    assert not [u for u in units if u["tests"]["basis"] == "unknown" and u["locations"]]


def test_an_uncleared_extraction_step_reads_as_a_lead() -> None:
    from types import SimpleNamespace

    from repowise.core.report.remediation.units import _uncleared_step

    fix = SimpleNamespace(
        action=SimpleNamespace(
            steps=(SimpleNamespace(text="Extract lines 10-40 of run into extractedHelper(a) -> b"),)
        )
    )
    assert _uncleared_step(fix) == (
        "Plan the break-up of run in stages behind tests. A first cut to check: lines 10-40"
    )
    fix.action.steps = (SimpleNamespace(text="Add a guard clause"),)
    assert _uncleared_step(fix) is None
