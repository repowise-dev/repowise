"""``repowise report remediation``: the build over a seeded index, the ``buckets``
sizer, the Markdown and CSV renderers, ``--from``, the plugin seams and a
baseline round trip."""

from __future__ import annotations

import copy
import csv
import io
import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from repowise.cli.commands.report_remediation_cmd import remediation_command
from repowise.core.report.remediation.buckets import BucketsSizer
from repowise.core.report.remediation.build import (
    RemediationError,
    build_remediation,
    check_document,
)
from repowise.core.report.remediation.member import DETAIL_SECTIONS
from repowise.core.report.remediation.model import validate
from repowise.core.report.remediation.render import (
    CSV_COLUMNS,
    MAX_UNITS_PER_PACKAGE,
    render_csv,
    render_markdown,
)
from repowise.core.report.remediation.seams import remediation_renderers, remediation_sizers
from tests.unit.core.test_report_remediation_portfolio import _seed

_FIXTURE = Path(__file__).parents[2] / "fixtures" / "remediation" / "document_v1.json"


def _fixture() -> dict[str, Any]:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
async def shop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    root = (tmp_path / "shop").resolve()
    await _seed(root)
    return root


def _scope(name: str = "shop", kind: str = "repo") -> dict[str, str]:
    return {"kind": kind, "name": name}


@pytest.fixture
def registered():
    """Register seam implementations for one test, then take them out again."""
    added: list[tuple[Any, str]] = []

    def add(seam: Any, name: str, impl: Any) -> None:
        seam.register(name, impl)
        added.append((seam, name))

    yield add
    for seam, name in added:
        seam._impls.pop(name, None)
        seam._owners.pop(name, None)


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------


async def test_build_over_a_seeded_index_validates_and_sizes_in_points(shop: Path) -> None:
    doc = await build_remediation([(None, shop)], _scope(), client="Example")
    assert validate(json.loads(json.dumps(doc))) == []
    assert doc["client"] == "Example"
    assert doc["repos"][0]["alias"] == "shop"
    assert doc["repos"][0]["inputs"] == {"coverage": False, "advisories": False}
    secret = next(u for u in doc["units"] if u["kind"] == "aws_access_key")
    assert secret["effort"] is None and secret["repo"] == "shop"
    pkg = next(p for p in doc["packages"] if secret["id"] in p["units"])
    assert pkg["phase"] == 0 and pkg["effort"]["hours"] is None
    assert pkg["effort"]["size_points"] >= 1
    assert doc["roadmap"][0]["packages"] == [pkg["id"]] and doc["roadmap"][0]["hours"] is None
    assert doc["sizing"]["sizer"] == "buckets"
    assert doc["sizing"]["values"]["bucket_weights"] == {"S": 1, "M": 2, "L": 3, "XL": 5}
    row = doc["portfolio"][0]
    assert row["backlog"]["packages"] == len(doc["packages"])
    assert row["disposition"] in ("invest", "contain", "maintain", "leave")
    assert set(doc["coverage"]["repos"]) == {"shop"}
    assert {s["id"] for s in doc["sections"]} <= set(DETAIL_SECTIONS)
    assert doc["finding_precision"]["rows_used"]
    assert doc["delta"] is None


async def test_a_member_with_no_index_is_listed_as_such(shop: Path, tmp_path: Path) -> None:
    ghost = tmp_path / "ghost"
    ghost.mkdir()
    doc = await build_remediation([("shop", shop), ("ghost", ghost)], _scope("estate", "workspace"))
    assert {"alias": "ghost", "name": "ghost", "indexed": False} in doc["repos"]
    assert [r["repo"] for r in doc["portfolio"]] == ["shop"]
    assert validate(doc) == []


async def test_baseline_round_trip_keeps_packages_and_reports_progress(shop: Path) -> None:
    first = await build_remediation([("shop", shop)], _scope())
    second = await build_remediation(
        [("shop", shop)], _scope(), baseline=json.loads(json.dumps(first))
    )
    assert [p["id"] for p in second["packages"]] == [p["id"] for p in first["packages"]]
    delta = second["delta"]
    assert delta["run"] == 2 and delta["comparable"] is True
    assert delta["counts"]["open"] == len(first["units"]) and delta["counts"]["new"] == 0
    assert validate(second) == []


async def test_new_units_after_a_baseline_go_to_rerun_packages(shop: Path) -> None:
    first = await build_remediation([("shop", shop)], _scope())
    baseline = copy.deepcopy(first)
    baseline["units"], baseline["packages"], baseline["quick_wins"] = [], [], []
    second = await build_remediation([("shop", shop)], _scope(), baseline=baseline)
    assert second["packages"] and all(p["id"].endswith("-r2") for p in second["packages"])
    assert second["delta"]["counts"]["new"] == len(second["units"])
    assert validate(second) == []


async def test_an_invalid_baseline_fails_loudly(shop: Path) -> None:
    with pytest.raises(RemediationError, match="not a valid remediation document"):
        await build_remediation([("shop", shop)], _scope(), baseline={"kind": "assessment"})


# ---------------------------------------------------------------------------
# The buckets sizer and the plugin seams
# ---------------------------------------------------------------------------


def test_buckets_is_the_default_and_writes_no_hours(tmp_path: Path) -> None:
    assert remediation_sizers.default == "buckets"
    sizer = BucketsSizer()
    profile = sizer.load(None)
    assert profile["grouping"] == {"max_package": 40, "min_package": 2}
    assert sizer.size_unit({"size": {"bucket": "L"}}, profile) is None
    assert sizer.size_package({}, [], profile) == {}
    described = sizer.describe(profile)
    assert described["profile"] == {"name": "buckets", "calibration": "none", "sha256": None}
    assert described["values"]["bucket_ceilings"]["lines"] == {"S": 40, "M": 150, "L": 400}

    path = tmp_path / "firm.yaml"
    path.write_text(
        "name: firm\ngrouping: {max_package: 20}\nphase_overrides: {wp-a-root-tests: 2}\n",
        encoding="utf-8",
    )
    loaded = sizer.load(path)
    assert loaded["name"] == "firm" and loaded["sha256"]
    assert loaded["grouping"] == {"max_package": 20, "min_package": 2}
    assert loaded["phase_overrides"] == {"wp-a-root-tests": 2}


class _HoursSizer:
    """A sizer plugin as a third party writes one: hours per unit and per package."""

    def load(self, profile: Path | None) -> dict[str, Any]:
        return {"name": "fake", "calibration": "uncalibrated_default", "setup": 2.0}

    def size_unit(self, unit: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any] | None:
        return {"hours": [1.0, 2.0, 4.0], "breakdown": {"base": 2.0}}

    def size_package(
        self, package: dict[str, Any], units: list[dict[str, Any]], profile: dict[str, Any]
    ) -> dict[str, Any]:
        n = len(units)
        return {
            "hours": [n + profile["setup"], 2 * n + profile["setup"], 4 * n + profile["setup"]],
            "breakdown": {"setup": profile["setup"]},
        }

    def describe(self, profile: dict[str, Any]) -> dict[str, Any]:
        return {
            "sizer": "fake-hours",
            "profile": {"name": "fake", "calibration": "uncalibrated_default", "sha256": None},
            "values": {"setup": profile["setup"]},
        }


async def test_a_plugin_sizer_writes_hours_through_the_seam(shop: Path, tmp_path, registered):
    registered(remediation_sizers, "fake-hours", _HoursSizer())
    profile = tmp_path / "profile.yaml"
    profile.write_text("sizer: fake-hours\n", encoding="utf-8")
    doc = await build_remediation([("shop", shop)], _scope(), sizing=profile)
    assert doc["sizing"]["sizer"] == "fake-hours"
    assert all(u["effort"]["hours"] == [1.0, 2.0, 4.0] for u in doc["units"])
    pkg = doc["packages"][0]
    n = len(pkg["units"])
    assert pkg["effort"]["hours"] == [n + 2.0, 2 * n + 2.0, 4 * n + 2.0]
    assert pkg["effort"]["size_points"] >= 1  # the size points stay
    phase = doc["roadmap"][pkg["phase"]]
    assert phase["hours"] is not None
    assert doc["portfolio"][0]["backlog"]["hours"]
    assert "h (" in render_markdown(doc)


def test_an_unknown_sizer_is_a_usage_error(tmp_path: Path) -> None:
    doc = tmp_path / "x"
    doc.mkdir()
    result = CliRunner().invoke(remediation_command, [str(doc), "--sizer", "nope"])
    assert result.exit_code == 2
    assert "no implementation 'nope'" in result.output


# ---------------------------------------------------------------------------
# Renderers
# ---------------------------------------------------------------------------


def test_markdown_follows_the_document_order() -> None:
    text = render_markdown(_fixture())
    order = [
        "# Remediation assessment: Example client",
        "Prepared with Repowise",
        "Evidence: repowise 0.65.0, stamp a41c0de",
        "## Executive summary",
        "## Estate portfolio",
        "## Remediation roadmap",
        "## Quick wins",
        "## Work packages",
        "## Per repository",
        "## Observations, not sized",
        "## What the analysis could not see",
        "## Method appendix",
    ]
    at = [text.index(h) for h in order]
    assert at == sorted(at)
    assert "WP-05 · Reduce complexity in loans (lending) · Phase 2" in text
    assert "Owners are counted, never named." in text


def test_markdown_caps_long_unit_lists_and_says_how_many_were_left_out() -> None:
    doc = _fixture()
    base = doc["units"][0]
    extra = [
        {**copy.deepcopy(base), "id": f"ru_{i:012x}"} for i in range(MAX_UNITS_PER_PACKAGE + 3)
    ]
    doc["units"] += extra
    doc["packages"][0]["units"] += [u["id"] for u in extra]
    assert validate(doc) == []
    text = render_markdown(doc)
    assert "... and 4 units more, listed in the JSON document." in text


def test_csv_has_one_row_per_package_and_per_unit() -> None:
    doc = _fixture()
    rows = list(csv.DictReader(io.StringIO(render_csv(doc))))
    assert tuple(rows[0]) == CSV_COLUMNS
    assert [r["record"] for r in rows].count("package") == len(doc["packages"])
    assert [r["record"] for r in rows].count("unit") == len(doc["units"])
    secret = next(r for r in rows if r["id"] == "ru_71eedb39ad74")
    assert secret["package"] == "wp-lending-payments-security" and secret["phase"] == "0"
    complexity = next(r for r in rows if r["id"] == "wp-lending-loans-complexity")
    assert "wp-lending-loans-tests" in complexity["depends_on"]


def test_csv_quotes_a_leading_formula_sign() -> None:
    doc = _fixture()
    doc["units"][0]["title"] = "=HYPERLINK(1)"
    assert "'=HYPERLINK(1)" in render_csv(doc)


# ---------------------------------------------------------------------------
# --from and plugin renderers
# ---------------------------------------------------------------------------


def test_from_renders_a_valid_document_without_an_index(tmp_path: Path) -> None:
    out = tmp_path / "r.md"
    result = CliRunner().invoke(
        remediation_command,
        ["--from", str(_FIXTURE), "--format", "markdown", "--out", str(out), "--client", "Acme"],
    )
    assert result.exit_code == 0, result.output
    assert out.read_text(encoding="utf-8").startswith("# Remediation assessment: Acme")


def test_from_rejects_an_invalid_document(tmp_path: Path) -> None:
    bad = _fixture()
    bad["packages"][0]["phase"] = 9
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    result = CliRunner().invoke(remediation_command, ["--from", str(path)])
    assert result.exit_code == 2
    assert "not a valid remediation document" in result.output


def test_a_plugin_renderer_gets_the_document_and_the_brand(tmp_path: Path, registered) -> None:
    seen: dict[str, Any] = {}

    def render(document: dict[str, Any], options: dict[str, Any]) -> bytes:
        seen.update(kind=document["kind"], brand=options.get("brand"))
        return b"PK\x03\x04binary"

    registered(remediation_renderers, "fake-docx", render)
    brand = tmp_path / "brand.yaml"
    brand.write_text("partner_name: Example\n", encoding="utf-8")
    args = ["--from", str(_FIXTURE), "--format", "fake-docx", "--brand", str(brand)]
    result = CliRunner().invoke(remediation_command, args)
    assert result.exit_code == 2 and "give --out FILE" in result.output

    out = tmp_path / "r.docx"
    result = CliRunner().invoke(remediation_command, [*args, "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert out.read_bytes().startswith(b"PK") and seen == {"kind": "remediation", "brand": brand}


def test_a_single_repo_with_no_index_exits_1(tmp_path: Path) -> None:
    result = CliRunner().invoke(remediation_command, [str(tmp_path), "--no-workspace"])
    assert result.exit_code == 1
    assert "No index for" in result.output


def test_json_is_the_document(tmp_path: Path) -> None:
    result = CliRunner().invoke(remediation_command, ["--from", str(_FIXTURE), "--format", "json"])
    assert result.exit_code == 0
    assert json.loads(result.output) == _fixture()
    check_document(json.loads(result.output))


@pytest.mark.parametrize("text", ["null", "[1]", '{"kind": "remediation", "units": ["a"]}'])
def test_a_malformed_document_is_a_usage_error(tmp_path: Path, text: str) -> None:
    path = tmp_path / "bad.json"
    path.write_text(text, encoding="utf-8")
    result = CliRunner().invoke(remediation_command, ["--from", str(path)])
    assert result.exit_code == 2, result.output
    assert "not a valid remediation document" in result.output


def test_a_broken_sizing_profile_is_a_usage_error(tmp_path: Path) -> None:
    profile = tmp_path / "p.yaml"
    profile.write_text("- just\n- a list\n", encoding="utf-8")
    result = CliRunner().invoke(remediation_command, [str(tmp_path), "--sizing", str(profile)])
    assert result.exit_code == 2
    assert "a sizing profile is a mapping" in result.output


def test_from_refuses_options_that_only_apply_when_building() -> None:
    result = CliRunner().invoke(
        remediation_command, ["--from", str(_FIXTURE), "--include-observations"]
    )
    assert result.exit_code == 2 and "--from renders an existing document" in result.output


def test_new_packages_depend_on_frozen_ones_and_withdrawn_units_leave_them() -> None:
    from repowise.core.report.remediation.backlog import BacklogContext
    from repowise.core.report.remediation.build import _plan_against_baseline

    doc = _fixture()
    units = copy.deepcopy(doc["units"])
    secret = next(u for u in units if u["kind"] == "aws_access_key")
    secret_pkg = next(p for p in doc["packages"] if secret["id"] in p["units"])
    tests_pkg = next(p for p in doc["packages"] if p["theme"] == "tests")
    test_unit = next(u for u in units if u["id"] in tests_pkg["units"])
    test_unit["status"] = "ack"
    baseline = {
        **doc,
        "units": [u for u in doc["units"] if u["id"] in (secret["id"], test_unit["id"])],
        "packages": [{**secret_pkg, "depends_on": []}, {**tests_pkg, "depends_on": []}],
        "quick_wins": [],
    }
    backlog = _plan_against_baseline(
        units, baseline, context=BacklogContext(), grouping={}, payoff=None
    )
    by_id = {p["id"]: p for p in backlog.packages}
    assert by_id[tests_pkg["id"]]["units"] == []  # acknowledged: out of the sold scope
    new = [p for p in backlog.packages if p["id"].endswith("-r2") and p["repo"] == "lending"]
    assert new
    for pkg in new:
        assert {"package": secret_pkg["id"], "rule": "dep.secrets_first"} in pkg["depends_on"]
        assert pkg["phase"] >= by_id[secret_pkg["id"]]["phase"]
