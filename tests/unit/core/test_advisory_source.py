"""The ``advisory-source`` seam: reading Syft, SPDX, CycloneDX and OSV files, and the join."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.inventory.advisories import (
    FileAdvisorySource,
    StoredAdvisories,
    advisory_sources,
    from_purl,
    join_usage,
    merge_mentions,
    parse_document,
)
from tests.unit.core.inventory_fixture import REPO, session  # noqa: F401  (fixture)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "advisories"


def _read(name: str):
    return FileAdvisorySource().read(str(FIXTURES / name))


def test_local_file_source_is_the_default():
    assert advisory_sources.default == "file"
    assert isinstance(advisory_sources.get(), FileAdvisorySource)


def test_syft():
    doc = _read("syft.json")
    assert doc.format == "syft"
    assert [(m.ecosystem, m.name, m.version) for m in doc.mentions] == [
        ("pypi", "requests", "2.31.0"),
        ("pypi", "urllib3", "2.0.7"),
        ("npm", "left-pad", "1.3.0"),
    ]


def test_spdx_takes_the_purl_and_keeps_packages_without_one():
    doc = _read("spdx.json")
    assert doc.format == "spdx"
    assert [(m.ecosystem, m.name, m.version) for m in doc.mentions] == [
        ("pypi", "pyyaml", "6.0.1"),
        (None, "requests", "2.31.0"),
    ]


def test_osv_record_and_scanner_output():
    record = _read("osv.json")
    assert record.format == "osv"
    (m,) = record.mentions
    assert (m.ecosystem, m.name, m.version) == ("pypi", "requests", None)
    assert m.advisories[0].id == "GHSA-9wx4-h78v-vm56"
    assert m.advisories[0].aliases == ("CVE-2024-35195",)

    scanner = _read("osv-scanner.json")
    assert [(m.name, m.version, [a.id for a in m.advisories]) for m in scanner.mentions] == [
        ("requests", "2.31.0", ["GHSA-9wx4-h78v-vm56"]),
        ("jinja2", "3.1.2", ["GHSA-h5c8-rqwp-cp95"]),
    ]
    # A list of records and an API ``vulns`` page read the same way.
    data = json.loads((FIXTURES / "osv.json").read_text(encoding="utf-8"))
    assert parse_document([data]).mentions == record.mentions
    assert parse_document({"vulns": [data]}).mentions == record.mentions


def test_cyclonedx_input_reads_nested_components():
    doc = parse_document(
        {
            "bomFormat": "CycloneDX",
            "specVersion": "1.6",
            "components": [
                {
                    "type": "library",
                    "name": "a",
                    "purl": "pkg:npm/%40s/a@1.0.0",
                    "components": [{"type": "library", "name": "b", "version": "2"}],
                }
            ],
        }
    )
    assert [(m.ecosystem, m.name, m.version) for m in doc.mentions] == [
        ("npm", "@s/a", "1.0.0"),
        (None, "b", "2"),
    ]


def test_unknown_documents_are_refused(tmp_path):
    with pytest.raises(ValueError):
        parse_document({"hello": "world"})
    bad = tmp_path / "x.json"
    bad.write_text("{nope", encoding="utf-8")
    with pytest.raises(ValueError):
        FileAdvisorySource().read(str(bad))
    with pytest.raises(ValueError, match="cannot be read"):
        FileAdvisorySource().read(str(tmp_path / "missing.json"))
    with pytest.raises(ValueError, match="cannot be read"):
        FileAdvisorySource().read(str(tmp_path))  # a directory
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    with pytest.raises(ValueError, match="nested too deeply"):
        FileAdvisorySource().read(str(deep))


def test_from_purl():
    assert from_purl("pkg:maven/org.apache/commons-text@1.9") == (
        "maven",
        "org.apache:commons-text",
        "1.9",
    )
    assert from_purl("pkg:golang/github.com/x/y@v1.2.0?type=module") == (
        "go",
        "github.com/x/y",
        "v1.2.0",
    )
    assert from_purl("not a purl") == (None, None, None)
    # A raw npm scope keeps its "@"; the version is after the last "@".
    assert from_purl("pkg:npm/@scope/pkg@1.0.0") == ("npm", "@scope/pkg", "1.0.0")
    assert from_purl("pkg:npm/@scope/pkg") == ("npm", "@scope/pkg", None)


async def test_join_by_name_reports_usage_and_unfound_advisories(session, tmp_path):  # noqa: F811
    result = await join_usage(session, REPO, tmp_path, str(FIXTURES / "osv-scanner.json"))
    assert result["format"] == "osv"
    assert result["mentions"] == 2
    (row,) = result["matched"]
    assert row["name"] == "requests" and row["declared"] is True
    assert [a["id"] for a in row["advisories"]] == ["GHSA-9wx4-h78v-vm56"]
    assert row["summary"]["reachability"]["reachable"] == 1
    assert {s["path"] for s in row["sites"]} >= {"src/app/util.py"}
    assert result["not_found"] == 1
    assert [r["name"] for r in result["not_found_with_advisories"]] == ["jinja2"]
    assert "exact version" in result["method"]


async def test_join_passes_declared_packages_to_a_plugged_source(session, tmp_path):  # noqa: F811
    from repowise.core.inventory.advisories import PackageMention, SourceDocument

    seen = {}

    class Feed:
        def read(self, location, *, packages=()):
            seen["packages"] = list(packages)
            return SourceDocument("osv", (PackageMention("requests", "pypi"),))

    advisory_sources.register("test-feed", Feed())
    try:
        result = await join_usage(session, REPO, tmp_path, "ignored", source="test-feed")
    finally:
        advisory_sources._impls.pop("test-feed")
    assert ("pypi", "requests") in seen["packages"]
    assert [r["name"] for r in result["matched"]] == ["requests"]


async def test_join_asks_a_plugged_source_for_the_registry_package_of_an_alias(session, tmp_path):  # noqa: F811
    from repowise.core.inventory.advisories import SourceDocument
    from repowise.core.persistence.models import ExternalSystem

    session.add(
        ExternalSystem(id=10, repository_id=REPO, name="db", package="pg", ecosystem="npm",
                       version="npm:pg@^8.11.0", declared_in="web/package.json")
    )  # fmt: skip
    await session.commit()
    seen = {}

    class Feed:
        def read(self, location, *, packages=()):
            seen["packages"] = list(packages)
            return SourceDocument("osv", ())

    advisory_sources.register("test-feed", Feed())
    try:
        await join_usage(session, REPO, tmp_path, "ignored", source="test-feed")
    finally:
        advisory_sources._impls.pop("test-feed")
    assert ("npm", "pg") in seen["packages"]
    assert ("npm", "db") not in seen["packages"]


def _vex(vulnerabilities, **doc):
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": "urn:uuid:11111111-2222-3333-4444-555555555555",
        "metadata": {"component": {"bom-ref": "app", "name": "shop", "version": "1.0"}},
        "components": [
            {"bom-ref": "c1", "name": "requests", "version": "2.31.0", "purl": "pkg:pypi/requests@2.31.0"},
            {"bom-ref": "c2", "name": "jinja2", "version": "3.1.2", "purl": "pkg:pypi/jinja2@3.1.2"},
        ],
        "vulnerabilities": vulnerabilities,
        **doc,
    }


def _by_package(doc):
    parsed = parse_document(doc)
    return parsed, {p.name: [a.id for a in p.advisories] for p in merge_mentions(parsed.mentions)}


def test_cyclonedx_vulnerabilities_land_on_the_components_they_name():
    parsed, found = _by_package(
        _vex(
            [
                {
                    "id": "CVE-2024-35195",
                    "description": "Session verify\nstays off.",
                    "references": [{"id": "GHSA-9wx4-h78v-vm56"}],
                    "recommendation": "Upgrade to 2.32.0",
                    "ratings": [
                        {"method": "OWASP", "score": 60, "severity": "critical"},
                        {"method": "CVSSv2", "score": 9.9},
                        {"method": "CVSSv31", "score": 5.6, "severity": "medium"},
                    ],
                    "affects": [{"ref": "c1", "versions": [{"range": "vers:pypi/<2.32.0"}]}],
                }
            ]
        )
    )
    assert parsed.format == "cyclonedx-vex"
    assert found == {"requests": ["CVE-2024-35195"], "jinja2": []}
    (a,) = parsed.mentions[0].advisories
    assert (a.severity, a.score, a.aliases) == ("medium", 5.6, ("GHSA-9wx4-h78v-vm56",))
    assert a.summary == "Session verify stays off."
    # A range this reader does not order and prose advice are never turned into a claim.
    assert (a.ranges, a.versions, a.fixed) == ((), (), ())


@pytest.mark.parametrize(
    ("ratings", "want"),
    [
        ([], (None, None)),
        ([{"severity": "low"}, {"severity": "high"}, {"severity": "none"}], (None, "high")),
        ([{"method": "CVSSv31", "vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}], (9.8, "critical")),
        ([{"method": "CVSSv2", "score": 9.8}], (9.8, "high")),
        ([{"method": "CVSSv31", "score": "9.8"}, {"severity": 3}, "x"], (None, None)),
    ],
)
def test_cyclonedx_ratings(ratings, want):
    parsed = parse_document(_vex([{"id": "CVE-1", "ratings": ratings, "affects": [{"ref": "c1"}]}]))
    (a,) = parsed.mentions[0].advisories
    assert (a.score, a.severity) == want


@pytest.mark.parametrize(
    ("state", "kept"),
    [
        ("not_affected", False),
        ("false_positive", False),
        ("resolved", False),
        ("resolved_with_pedigree", False),
        ("exploitable", True),
        ("in_triage", True),
        (["resolved"], True),
    ],
)
def test_cyclonedx_analysis_state_decides_whether_a_vulnerability_stands(state, kept):
    vuln = {"id": "CVE-1", "analysis": {"state": state}, "affects": [{"ref": "c1"}]}
    parsed, found = _by_package(_vex([vuln]))
    assert found["requests"] == (["CVE-1"] if kept else [])
    assert parsed.cleared == (0 if kept else 1)


def test_cyclonedx_version_status_clears_only_the_component_version_it_names():
    def affects(version):
        return [{"ref": "c1", "versions": [{"version": version, "status": "unaffected"}]}]

    assert _by_package(_vex([{"id": "CVE-1", "affects": affects("2.31.0")}]))[1]["requests"] == []
    assert _by_package(_vex([{"id": "CVE-1", "affects": affects("2.0.0")}]))[1]["requests"] == ["CVE-1"]


@pytest.mark.parametrize(
    ("affects", "package"),
    [
        ([{"ref": "urn:cdx:11111111-2222-3333-4444-555555555555/1#c1"}], "requests"),
        # Another document's "c1", or another version's, is not this one's.
        ([{"ref": "urn:cdx:11111111-2222-3333-4444-555555555555/2#c1"}],
         "urn:cdx:11111111-2222-3333-4444-555555555555/2#c1"),
        ([{"ref": "urn:cdx:99999999-2222-3333-4444-555555555555/1#c1"}],
         "urn:cdx:99999999-2222-3333-4444-555555555555/1#c1"),
        ([{"ref": "urn:cdx:99999999-2222-3333-4444-555555555555/1#pkg%3Apypi%2Fflask%402.0"}], "flask"),
        ([{"ref": "pkg:pypi/flask@2.0"}], "flask"),
        ([{"ref": "app"}], "shop"),
        ([], "(no component named)"),
        ([{"ref": " "}], "(no component named)"),
    ],
)  # fmt: skip
def test_a_cyclonedx_vulnerability_is_never_dropped(affects, package):
    _, found = _by_package(_vex([{"id": "CVE-1", "affects": affects}]))
    assert found[package] == ["CVE-1"]
    assert sum(len(v) for v in found.values()) == 1


@pytest.mark.parametrize("empty", [None, [], "x"])
def test_a_cyclonedx_sbom_without_vulnerabilities_is_a_package_list(empty):
    assert parse_document(_vex(empty)).format == "cyclonedx"


def test_a_purl_ref_lands_on_the_component_with_that_purl():
    graph = [{"ref": "app", "dependsOn": ["c2"]}, {"ref": "c2", "dependsOn": ["c1"]}]
    parsed = parse_document(
        _vex([{"id": "CVE-1", "affects": [{"ref": "pkg:pypi/requests@2.31.0"}]}], dependencies=graph)
    )
    requests, _jinja2 = parsed.mentions  # no third mention beside the component
    assert ([a.id for a in requests.advisories], requests.direct) == (["CVE-1"], False)


def test_cyclonedx_vulnerabilities_without_an_id_stay_apart():
    _, found = _by_package(_vex([{"affects": [{"ref": "c1"}]}, {"affects": [{"ref": "c1"}]}]))
    assert found["requests"] == ["unidentified-1", "unidentified-2"]


def test_a_component_without_a_purl_does_not_hide_the_advisory():
    from datetime import UTC, datetime

    bare = {"bom-ref": "c0", "name": "requests"}
    doc = _vex([{"id": "CVE-1", "affects": [{"ref": "c1"}]}])
    doc["components"].insert(0, bare)
    parsed = parse_document(doc)
    stored = StoredAdvisories(parsed.format, None, None, datetime.now(UTC), merge_mentions(parsed.mentions))
    assert [a.id for a in stored.get("pypi", "requests").advisories] == ["CVE-1"]
