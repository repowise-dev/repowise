"""``repowise report remediation``: the build over a seeded index, the ``buckets``
sizer, the Markdown and CSV renderers, ``--from``, the plugin seams and a
baseline round trip."""

from __future__ import annotations

import contextlib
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
from tests.unit.persistence.test_remediation_units import keys_sized

_FIXTURE = Path(__file__).parents[2] / "fixtures" / "remediation" / "document_v1.json"


def _fixture() -> dict[str, Any]:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _sized_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """The seeded index holds provider keys: size them, so a build has packages to plan."""
    from repowise.core.report.remediation import build

    monkeypatch.setattr(build, "load_finding_precision", keys_sized)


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
    assert (
        text.count("owners are counted, never ranked or named") == 2
    )  # cover and method, once each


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
    assert "... and 4 units more, listed in the JSON and CSV." in text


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


@pytest.mark.parametrize("key", ["repos", "sections", "roadmap"])
def test_a_null_row_is_refused_before_a_renderer_reads_it(key: str) -> None:
    doc = {**_fixture(), key: [None]}
    with pytest.raises(RemediationError, match=f"{key}: an entry is not an object"):
        check_document(doc)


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
    from repowise.core.report.remediation.backlog import BacklogContext, unit_weight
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
        units,
        baseline,
        context=BacklogContext(),
        grouping={},
        weight=unit_weight,
        payoff=None,
    )
    by_id = {p["id"]: p for p in backlog.packages}
    assert by_id[tests_pkg["id"]]["units"] == []  # acknowledged: out of the sold scope
    new = [p for p in backlog.packages if p["id"].endswith("-r2") and p["repo"] == "lending"]
    assert new
    for pkg in new:
        assert {"package": secret_pkg["id"], "rule": "dep.secrets_first"} in pkg["depends_on"]
        assert pkg["phase"] >= by_id[secret_pkg["id"]]["phase"]


async def _add_key(root: Path, path: str) -> None:
    from repowise.core.persistence.models import SecurityFinding

    async with _store(root) as session:
        rid = await _repo_id(session)
        session.add(
            SecurityFinding(
                repository_id=rid,
                file_path=path,
                kind="aws_access_key",
                severity="high",
                line_number=9,
                commit_sha="",
                snippet="AWS_KEY = 'AKIA1234567890ABCDEF'",
            )
        )


async def _drop_key(root: Path, path: str) -> None:
    from sqlalchemy import delete

    from repowise.core.persistence.models import SecurityFinding

    async with _store(root) as session:
        await session.execute(delete(SecurityFinding).where(SecurityFinding.file_path == path))


@contextlib.asynccontextmanager
async def _store(root: Path):
    from repowise.core.persistence import create_engine, create_session_factory, get_session

    engine = create_engine(f"sqlite+aiosqlite:///{(root / '.repowise' / 'wiki.db').as_posix()}")
    try:
        async with get_session(create_session_factory(engine)) as session:
            yield session
    finally:
        await engine.dispose()


async def _repo_id(session: Any) -> str:
    from sqlalchemy import select

    from repowise.core.persistence.models import Repository

    return (await session.execute(select(Repository.id))).scalar_one()


async def test_two_reruns_keep_the_first_baselines_sizes_and_earlier_progress(shop: Path) -> None:
    await _add_key(shop, "api/c.py")
    first = await build_remediation([("shop", shop)], _scope())
    secrets = {u["id"] for u in first["units"] if u["kind"] == "aws_access_key"}
    pkg_id = next(p["id"] for p in first["packages"] if secrets <= set(p["units"]))
    assert len(secrets) == 2

    await _drop_key(shop, "api/c.py")  # and the file is not on disk: removed
    second = await build_remediation(
        [("shop", shop)], _scope(), baseline=json.loads(json.dumps(first))
    )
    third = await build_remediation(
        [("shop", shop)], _scope(), baseline=json.loads(json.dumps(second))
    )
    for run, doc in ((2, second), (3, third)):
        pkg = next(p for p in doc["packages"] if p["id"] == pkg_id)
        assert set(pkg["baseline_units"]) == secrets == set(pkg["baseline_sizes"])
        assert len(pkg["units"]) == 1 and len(pkg["files"]) == 1
        assert pkg["scope"].startswith("1 unit in 1 file")
        assert pkg["acceptance"][0] == "its unit closed when this report is re-run against this one"
        row = next(r for r in doc["delta"]["packages"] if r["id"] == pkg_id)
        assert doc["delta"]["run"] == run
        assert (row["units_resolved"], row["units_total"]) == (1, 2)
        assert (row["size_points_resolved"], row["size_points_total"]) == (1, 2)
        assert validate(doc) == []
    assert [p["id"] for p in third["packages"]] == [p["id"] for p in first["packages"]]


def _rerun(units: list[dict[str, Any]], baseline: dict[str, Any], weight: Any = None) -> Any:
    from repowise.core.report.remediation.backlog import (
        BacklogContext,
        link_tests_first,
        unit_weight,
    )
    from repowise.core.report.remediation.build import _plan_against_baseline

    return _plan_against_baseline(
        link_tests_first(units),
        baseline,
        context=BacklogContext(),
        grouping={},
        weight=weight or unit_weight,
        payoff=None,
    )


@pytest.mark.parametrize("status", ["open", "ack"])
def test_a_new_unit_never_duplicates_the_test_unit_a_baseline_package_holds(status: str) -> None:
    doc = _fixture()
    tests_pkg = next(p for p in doc["packages"] if p["theme"] == "tests")
    held = next(u for u in doc["units"] if u["id"] in tests_pkg["units"])
    complexity = next(
        u for u in doc["units"] if u["theme"] == "complexity" and u["tests"]["missing"]
    )
    # A stored finding, not the planner's own characterization unit, so its id differs.
    held.update(id="ru_0123456789ab", kind="untested_complexity", status=status)
    tests_pkg.update(units=[held["id"]], depends_on=[])
    baseline = {**doc, "units": [held], "packages": [tests_pkg], "quick_wins": []}

    backlog = _rerun([held, complexity], baseline)

    assert [u["id"] for u in backlog.units if u["theme"] == "tests"] == [held["id"]]
    (new,) = [p for p in backlog.packages if p["id"].endswith("-r2")]
    assert new["units"] == [complexity["id"]]
    edge = {"package": tests_pkg["id"], "rule": "dep.tests_first"}
    assert (edge in new["depends_on"]) is (status == "open")


def test_a_baseline_package_follows_its_open_units() -> None:
    doc = _fixture()
    pkg = next(p for p in doc["packages"] if p["theme"] == "complexity")
    gone, kept = pkg["units"]
    units = [u for u in doc["units"] if u["id"] != gone]

    after = next(p for p in _rerun(units, doc).packages if p["id"] == pkg["id"])
    assert after["units"] == [kept] and after["baseline_units"] == [gone, kept]
    assert after["files"][0]["functions"] == ["late_fee"]
    assert after["scope"].startswith("1 unit in 1 file and 1 function.")
    assert (after["title"], after["phase"]) == (pkg["title"], pkg["phase"])

    none = [u for u in units if u["id"] != kept]
    backlog = _rerun(none, doc)
    closed = next(p for p in backlog.packages if p["id"] == pkg["id"])
    assert closed["files"] == [] and closed["effort"]["size_points"] == 0
    assert closed["scope"] == "No unit of this package is open in this run."
    text = render_markdown(
        {**doc, "units": backlog.units, "packages": backlog.packages, "quick_wins": []}
    )
    assert f"| {pkg['title']} | closed |" in text


async def test_a_partial_estimate_groups_in_hours_and_says_it_is_partial(shop, registered) -> None:
    class Partial(_HoursSizer):
        def size_unit(self, unit: dict[str, Any], profile: dict[str, Any]) -> Any:
            path = unit["locations"][0]["path"]
            return None if path == "api/c.py" else super().size_unit(unit, profile)

    registered(remediation_sizers, "partial", Partial())
    await _add_key(shop, "api/c.py")
    doc = await build_remediation([("shop", shop)], _scope(), sizer="partial")
    unsized = [u for u in doc["units"] if u["effort"] is None]
    assert len(unsized) == 1 and len(doc["units"]) == 2
    text = render_markdown(doc)
    assert "partial: 1 unit with no estimate" in text
    assert "no estimate |" in text


def test_one_measure_weighs_every_unit_of_a_run() -> None:
    from repowise.core.report.remediation.build import _weigher

    def unit(bucket: str, hours: float | None) -> dict[str, Any]:
        effort = {"hours": [hours, hours, hours]} if hours else None
        return {"size": {"bucket": bucket}, "effort": effort}

    sized, unsized = unit("M", 20.0), unit("XL", None)
    weigh = _weigher([sized, unsized])
    assert weigh(sized) == 20.0 and weigh(unsized) == 50.0  # 10 h a point, 5 points
    assert _weigher([unsized])(unsized) == 5.0  # no hours at all: size points


def test_critical_risks_leave_hotspots_in_their_own_column() -> None:
    text = render_markdown(_fixture())
    row = next(line for line in text.splitlines() if line.startswith("| 9 size points | 5 |"))
    assert row == "| 9 size points | 5 | 2 | 1 | 1 | 1 | 18% |"
    assert "| Live secrets | Reached advisories | At-risk hotspots |" in text
    assert "A size point is a relative size, not hours." in text
    assert "(secrets first)" in text and "dep.secrets_first" not in text


def test_a_shared_database_is_named_when_the_repo_has_no_index(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("REPOWISE_DB_URL", "sqlite:///elsewhere.db")
    result = CliRunner().invoke(remediation_command, [str(tmp_path), "--no-workspace"])
    assert result.exit_code == 1
    assert "not the database REPOWISE_DB_URL names" in " ".join(result.output.split())


def test_a_phase_override_names_a_new_package_by_its_printed_id() -> None:
    from repowise.core.report.remediation.backlog import BacklogContext, unit_weight
    from repowise.core.report.remediation.build import _plan_against_baseline

    doc = _fixture()
    baseline = {**doc, "units": [], "packages": [], "quick_wins": []}
    wanted = "wp-lending-loans-complexity-r2"
    backlog = _plan_against_baseline(
        doc["units"],
        baseline,
        context=BacklogContext(phase_overrides={wanted: 3}),
        grouping={},
        weight=unit_weight,
        payoff=None,
    )
    pkg = next(p for p in backlog.packages if p["id"] == wanted)
    assert pkg["phase"] == 3 and pkg["phase_override"]["requested"] == 3


def test_an_edge_a_frozen_package_will_not_get_never_blocks_a_new_one() -> None:
    from repowise.core.report.remediation.backlog_links import dependency_edges

    def unit(uid: str, kind: str, path: str) -> dict[str, Any]:
        return {
            "id": uid,
            "repo": "r",
            "theme": "structure",
            "kind": kind,
            "locations": [{"path": path}],
            "facts": {},
            "size": {},
        }

    units = [
        unit("1", "split_file", "a/x.py"),
        unit("2", "break_cycle", "z/y.py"),
        unit("3", "split_file", "z/y.py"),
        unit("4", "break_cycle", "a/x.py"),
    ]
    held = {"1": "A", "2": "A", "3": "Z", "4": "Z"}
    cycles = {"r": frozenset({"a/x.py", "z/y.py"})}
    edges = dependency_edges(units, held, cycles, sources={"Z"})
    assert edges == {"Z": [{"package": "A", "rule": "dep.cycle_before_split"}]}


def test_markdown_survives_zero_hours_and_a_plugin_weight_list() -> None:
    doc = _fixture()
    for unit in doc["units"]:
        unit["effort"] = {"hours": [0.0, 0.0, 0.0]}
    doc["sizing"]["values"] = {"bucket_weights": [1, 2, 3, 5]}
    for pkg in doc["packages"]:
        pkg["effort"]["hours"] = [0, 0, 0]
    text = render_markdown(doc)
    assert "**What we found.** 6 units of work in 5 work packages across 2 repositories." in text


def test_a_closed_package_takes_no_heat_map_row() -> None:
    from repowise.core.report.remediation.portfolio import heat_map

    doc = _fixture()
    next(p for p in doc["packages"] if p["repo"] == "portal")["units"] = []
    heat = heat_map(doc)
    assert heat["by"] == "component" and "(root)" not in heat["rows"]


@pytest.mark.parametrize("line", ["phase_overrides: {wp-a: 9}", "disposition_overrides: {a: keep}"])
def test_an_unknown_override_value_is_a_usage_error(tmp_path: Path, line: str) -> None:
    profile = tmp_path / "p.yaml"
    profile.write_text(line + "\n", encoding="utf-8")
    result = CliRunner().invoke(remediation_command, [str(tmp_path), "--sizing", str(profile)])
    assert result.exit_code == 2 and "is not one of" in " ".join(result.output.split())


@pytest.mark.parametrize("line", ["phase_overrides: [wp-a]", "disposition_overrides: keep"])
def test_an_override_that_is_not_a_mapping_is_a_usage_error(tmp_path: Path, line: str) -> None:
    profile = tmp_path / "p.yaml"
    profile.write_text(line + "\n", encoding="utf-8")
    result = CliRunner().invoke(remediation_command, [str(tmp_path), "--sizing", str(profile)])
    assert result.exit_code == 2 and "expected a mapping" in " ".join(result.output.split())


def test_a_live_credential_outside_every_package_is_named_in_the_summary() -> None:
    doc = _fixture()
    doc.update(units=[], packages=[], quick_wins=[], roadmap=[])
    doc["portfolio"][0]["critical_risks"]["live_secrets"] = 1
    text = render_markdown(doc)
    assert "No open unit of work" in text and "Check the credentials by hand" in text
    assert "Check the credentials by hand" not in render_markdown(_fixture())


def test_missing_evidence_never_reads_as_a_zero() -> None:
    doc = _fixture()
    for row in doc["portfolio"]:
        row["critical_risks"] = {
            "live_secrets": 0,
            "reached_advisories": None,
            "at_risk_hotspots_fixed": None,
        }
    text = render_markdown(doc)
    assert "| 0 | not checked | not checked | " in text
    assert "0 (advisories not checked)" in text
    doc["portfolio"][0]["critical_risks"]["reached_advisories"] = 2
    text = render_markdown(doc)
    assert "| 0 | 2 found | not checked | " in text
    assert "calls or imports; not checked in 1 of 2 repositories" in text
    assert "2 reached advisories need containment first." in text
    assert "0 live credentials" not in text and "0 reached advisories" not in text


def test_the_quadrant_places_by_measure_and_names_what_was_set() -> None:
    doc = _fixture()
    lending, portal = doc["portfolio"]
    lending.update(quadrant="leave", disposition="invest")
    portal.update(quadrant=None, disposition=None)
    text = render_markdown(doc)
    assert "Leave: lending (set to invest)" in text and "Invest: none" in text
    assert "Not placed, with no history or no health score: portal." in text


def test_at_risk_share_weighs_scored_code() -> None:
    doc = _fixture()
    doc["portfolio"][0].update(at_risk_share=0.5, nloc=99_000, scored_nloc=1_000)
    doc["portfolio"][1].update(at_risk_share=0.1, nloc=1_000, scored_nloc=1_000)
    assert "| 30% |" in render_markdown(doc)


def test_the_lowest_health_comes_from_the_evidence_not_the_order() -> None:
    doc = _fixture()
    assert "the lowest health" not in render_markdown(doc)  # no unit carries a file health
    for pkg, health in zip(doc["packages"], (6.0, 2.5, 4.0), strict=False):
        unit = next(u for u in doc["units"] if u["id"] == pkg["units"][0])
        unit["facts"].setdefault("extra", {})["file_health"] = health
    unit = next(u for u in doc["units"] if u["id"] == doc["packages"][1]["units"][0])
    where = unit["locations"][0]["path"]
    text = render_markdown(doc)
    assert f"the lowest health is in {where} (component {unit['component']}) in " in text
    assert doc["packages"][1]["title"] + ": 2.5" not in text


def test_no_repository_read_means_no_risk_was_checked() -> None:
    doc = _fixture()
    doc.update(portfolio=[], units=[], packages=[], quick_wins=[], roadmap=[])
    text = render_markdown(doc)
    assert "| not checked | not checked | not checked |" in text


def test_a_folded_package_splits_across_its_components_in_the_heat_map() -> None:
    doc = _fixture()
    doc["packages"] = [p for p in doc["packages"] if p["repo"] == "lending"]
    doc["packages"][0]["component"] = None
    ids = doc["packages"][0]["units"]
    other = next(p for p in doc["packages"][1:] if p["units"])
    ids.append(other["units"].pop())
    for n, uid in enumerate(ids):
        next(u for u in doc["units"] if u["id"] == uid)["component"] = f"c{n}"
    text = render_markdown(doc)
    assert "| c0 |" in text and f"| c{len(ids) - 1} |" in text
    assert "code outside any component" not in text and "(root)" not in text


def test_tests_that_were_not_counted_do_not_read_as_none() -> None:
    doc = _fixture()
    pkg = doc["packages"][0]
    pkg["protecting_tests"] = {"reaching": 0, "top_files": [], "missing": []}
    unit = next(u for u in doc["units"] if u["id"] == pkg["units"][0])
    pkg["units"] = [unit["id"]]
    for basis, says in (
        ("graph", "0 test files reach these units."),
        ("none", "0 test files reach these units."),
        ("measured", "measured by the coverage report, which names no test file."),
        ("unknown", "not looked up."),
    ):
        unit["tests"] = {"reaching": [], "basis": basis}
        assert f"**Tests that protect it**: {says}" in render_markdown(doc)


def test_csv_marks_a_closed_package_and_a_partial_estimate() -> None:
    doc = _fixture()
    doc["units"][0]["effort"] = {"hours": [1.0, 2.0, 3.0]}
    doc["packages"][1]["units"] = []
    rows = list(csv.DictReader(io.StringIO(render_csv(doc))))
    packages = [r for r in rows if r["record"] == "package"]
    assert [r["status"] for r in packages[:3]] == ["open", "closed", "open"]
    assert packages[2]["units_without_hours"] == str(len(doc["packages"][2]["units"]))


def test_a_repository_that_was_not_read_leaves_the_risks_not_fully_checked() -> None:
    doc = _fixture()
    for row in doc["portfolio"]:
        row["critical_risks"] = dict.fromkeys(row["critical_risks"], 0)
    assert "not checked" not in render_markdown(doc).split("## Estate portfolio")[0]
    doc["repos"].append({"alias": "legacy", "name": "legacy", "indexed": False})
    text = render_markdown(doc)
    assert "| 0 found | 0 found | 0 found |" in text
    assert "not checked in 1 of 3 repositories" in text


def test_the_reason_there_is_no_open_work() -> None:
    doc = _fixture()
    doc.update(packages=[], quick_wins=[], roadmap=[])
    for unit in doc["units"]:
        unit["status"] = "ack"
    assert "every unit was answered or closed" in render_markdown(doc)
    doc["units"] = []
    held = render_markdown(doc)
    assert "which is not a clean bill" in held and "observation-only in this release" in held
    doc["observations"] = {"counts": {}, "items": []}
    assert "nothing in scope cleared the finding precision table" in render_markdown(doc)


def test_a_closed_dependency_says_so() -> None:
    doc = _fixture()
    pkg = next(p for p in doc["packages"] if p["depends_on"])
    first = pkg["depends_on"][0]["package"]
    next(p for p in doc["packages"] if p["id"] == first)["units"] = []
    assert ", closed)" in render_markdown(doc)


def test_one_scale_per_metric_and_no_repository_suffix_in_a_single_repo_document() -> None:
    doc = _fixture()
    doc["repos"] = doc["repos"][:1]
    doc["portfolio"] = doc["portfolio"][:1]
    repo = doc["repos"][0]["alias"]
    check = {"basis": "inferred", "method": "m", "details": [], "data": {}}
    doc["sections"] = [
        {
            "title": "Test reach",
            "summary": "s",
            "repo": repo,
            "checks": [
                {**check, "name": "test-reach", "score": 3.4, "reason": "34 of 100 reached"},
                {**check, "name": "line-coverage", "score": -1, "reason": "no report"},
            ],
        }
    ]
    text = render_markdown(doc)
    assert "### Test reach\n" in text and f"Test reach ({repo})" not in text
    assert "|  | inferred | 34%: 34 of 100 reached |" in text
    assert "| ? | inferred | no report |" in text
    assert "**Terms.** Health is a file score from 1 to 10" in text
    assert "Hotspot health below 7 of 10" in text
    assert "never fewer than 13 (one a week)" in text


def test_a_deleted_file_still_imported_stays_open_in_its_package() -> None:
    from types import SimpleNamespace

    from repowise.core.report.remediation.build import _still_referenced

    doc = _fixture()
    old = next(u for u in doc["units"] if u["locations"] and u["status"] == "open")
    path = old["locations"][0]["path"]
    member = SimpleNamespace(
        alias=old["repo"],
        referenced=lambda _repo, p: ["src/main.py", "src/cli.py"] if p == path else [],
    )
    (kept,) = _still_referenced(doc, [], [member])
    assert kept["id"] == old["id"]
    assert kept["facts"]["extra"]["still_referenced_from"] == ["src/main.py", "src/cli.py"]
    assert kept["first_step"].startswith(f"Remove the references to {path} left in src/main.py")
    # Present in this run, or nothing imports it: not carried.
    assert _still_referenced(doc, [old], [member]) == []
    member.referenced = lambda *_a: []
    assert _still_referenced(doc, [], [member]) == []


def test_csv_carries_size_points_line_and_acceptance() -> None:
    import csv
    import io

    doc = _fixture()
    rows = list(csv.DictReader(io.StringIO(render_csv(doc))))
    unit = next(r for r in rows if r["record"] == "unit" and r["path"])
    assert unit["size_points"] and unit["line_start"]
    pkg = next(r for r in rows if r["record"] == "package" and r["status"] == "open")
    assert pkg["acceptance"]
