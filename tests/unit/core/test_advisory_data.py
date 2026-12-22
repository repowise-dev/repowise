"""Advisory data kept from OSV input: severity, affected symbols, ranges, fixes, and the stored document."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.inventory.advisories import (
    Advisory,
    FileAdvisorySource,
    join_usage,
    load_advisories,
    merge_mentions,
    parse_document,
)
from repowise.core.inventory.osv import (
    AffectedImport,
    cvss_base_score,
    dedupe_by_alias,
    extract_affected_imports,
    extract_fixed_version,
    pick_fixed,
    severity_from_osv,
)
from repowise.core.inventory.versions import affected_by, compare_versions, exact_version
from tests.unit.core.inventory_fixture import REPO, session  # noqa: F401  (fixture)

# -- versions ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("eco", "a", "b", "want"),
    [
        ("pypi", "1.0rc1", "1.0", -1),
        ("pypi", "1.0.post1", "1.0", 1),
        ("pypi", "2.10.0", "2.9.0", 1),
        ("npm", "1.0.0-rc.1", "1.0.0", -1),
        ("npm", "1.0.0-alpha.2", "1.0.0-alpha.10", -1),
        ("npm", "1.0.0-alpha", "1.0.0-alpha.1", -1),
        ("npm", "1.0.0+build.5", "1.0.0", 0),
        ("go", "v1.10.0", "v1.9.9", 1),
        ("go", "v0.0.0-20230101000000-abcdef123456", "v0.0.1", -1),
        ("go", "v2.0.0+incompatible", "v2.0.0", 0),
        ("cargo", "0.10.0", "0.9.0", 1),
        ("maven", "2.0.0.M1", "2.0.0.RC1", -1),
        ("maven", "2.0.0.RC1", "2.0.0.RELEASE", -1),
        ("maven", "5.3.20.RELEASE", "5.3.20", 0),
        ("maven", "5.6.15.Final", "5.6.15", 0),
        ("maven", "1.0.GA", "1", 0),
        ("maven", "1.0-SNAPSHOT", "1.0", -1),
        ("maven", "1.0-rc1", "1.0-SNAPSHOT", -1),
        ("maven", "1.0-cr1", "1.0-rc1", 0),
        ("maven", "1.0-a1", "1.0-alpha-1", 0),
        ("maven", "1.0-alpha-1", "1.0-beta-1", -1),
        ("maven", "1.0", "1.0-sp", -1),
        ("maven", "1.0-sp", "1.0-whatever", -1),  # unknown qualifiers sort last
        ("maven", "Hoxton.RELEASE", "Hoxton.SR1", -1),
        ("maven", "Hoxton.SR9", "Hoxton.SR10", -1),
        ("maven", "2.9.10.8", "2.10.0", -1),
        ("maven", "1-foo", "1-1", -1),  # .qualifier = -qualifier < -number < .number
        ("maven", "1-1", "1.1", -1),
        ("maven", "1.foo", "1-foo", 0),
        ("maven", "1.0.0-foo.0.0", "1-foo", 0),
        ("maven", "1.foo.1", "1.0.foo.1", -1),  # a zero before a qualifier between dots counts
        ("nuget", "1.0", "1.0.0.0", 0),
        ("nuget", "01.02.03", "1.2.3", 0),
        ("nuget", "1.0.0.1", "1.0.0", 1),
        ("nuget", "1.0.0-Beta", "1.0.0-beta", 0),
        ("nuget", "1.0.0-beta.2", "1.0.0-beta.10", -1),
        ("nuget", "1.0.0-beta", "1.0.0", -1),
        ("nuget", "1.0.0+sha.abc", "1.0.0", 0),
        ("nuget", "13.0.1", "9.0.1", 1),
    ],
)
def test_versions_order_per_ecosystem(eco, a, b, want):
    assert compare_versions(eco, a, b) == want


def test_unknown_orders_give_none():
    assert compare_versions("composer", "1.0", "2.0") is None
    assert compare_versions("maven", "LATEST", "1.0") is None  # a meta-version names no version
    assert compare_versions("maven", "${spring.version}", "1.0") is None
    assert compare_versions("nuget", "1.*", "1.0") is None  # a floating version is a range
    assert compare_versions("npm", "1.0", "1.0.0") is None  # not SemVer
    assert compare_versions("pypi", "not a version", "1.0") is None


@pytest.mark.parametrize(
    ("eco", "spec", "want"),
    [
        ("pypi", "==2.31.0", "2.31.0"),
        ("pypi", "6.0.1", "6.0.1"),
        ("pypi", ">=2.31", None),
        ("pypi", "~=2.31", None),
        ("pypi", "==2.*", None),
        ("pypi", "*", None),
        ("npm", "1.2.3", "1.2.3"),
        ("npm", "=1.2.3", "1.2.3"),
        ("npm", "^1.2.3", None),
        ("npm", "1.x", None),
        ("cargo", "=1.2.3", "1.2.3"),
        ("cargo", "1.2.3", None),  # a bare cargo version is a caret range
        ("go", "v1.2.3", None),  # a go.mod require is a minimum
        ("maven", "1.2.3", None),  # the declaring file decides: see below
        ("maven", "[1.2.3]", None),
        ("nuget", "13.0.1", "13.0.1"),
        ("nuget", "[13.0.1]", "13.0.1"),
        ("nuget", "[1.0,2.0)", None),
        ("nuget", "1.*", None),
        ("pypi", None, None),
    ],
)
def test_exact_version(eco, spec, want):
    assert exact_version(eco, spec) == want


def test_an_npm_alias_pins_its_registry_package_only():
    assert exact_version("npm", "npm:@sentry/node@8.0.0", package="@sentry/node") == "8.0.0"
    assert exact_version("npm", "npm:pg-native@3.0.0", package="pg") is None
    assert exact_version("npm", "npm:pg@^8.11.0", package="pg") is None


def test_a_bare_maven_version_pins_only_in_a_pom():
    # Maven uses the nearest declaration; Gradle (recorded as maven) takes the
    # highest version any path asks for, so its bare version is a minimum.
    assert exact_version("maven", "2.14.1", "services/api/pom.xml") == "2.14.1"
    assert exact_version("maven", "[2.14.1]", "pom.xml") == "2.14.1"
    assert exact_version("maven", "[1.0,2.0)", "pom.xml") is None
    assert exact_version("maven", "[2.14.1]", "build.gradle") is None
    assert exact_version("maven", "2.14.1", "build.gradle.kts") is None
    assert exact_version("maven", "2.14.1", "gradle/libs.versions.toml") is None
    assert exact_version("maven", "RELEASE", "pom.xml") is None


def test_affected_ranges_follow_the_osv_evaluation():
    two_windows = [
        [("introduced", "1.0"), ("fixed", "1.5"), ("introduced", "2.0"), ("fixed", "2.5")]
    ]
    assert affected_by("pypi", "1.2", two_windows) is True
    assert affected_by("pypi", "1.7", two_windows) is False
    assert affected_by("pypi", "2.4", two_windows) is True
    assert affected_by("pypi", "2.5", two_windows) is False
    assert affected_by("pypi", "0.9", two_windows) is False
    since_zero = [[("introduced", "0"), ("last_affected", "3.0.0")]]
    assert affected_by("npm", "3.0.0", since_zero) is True
    assert affected_by("npm", "3.0.1", since_zero) is False
    assert affected_by("go", "v1.4.0", [[("introduced", "0"), ("fixed", "v1.5.0")]]) is True
    log4shell = [[("introduced", "2.0-beta9"), ("fixed", "2.15.0")]]
    assert affected_by("maven", "2.14.1", log4shell) is True
    assert affected_by("maven", "2.0-alpha1", log4shell) is False
    assert affected_by("maven", "2.15.0", log4shell) is False
    assert affected_by("nuget", "12.0.3", [[("introduced", "0"), ("fixed", "13.0.1")]]) is True
    assert affected_by("nuget", "13.0.1", [[("introduced", "0"), ("fixed", "13.0.1")]]) is False


def test_undecidable_stays_none():
    rng = [[("introduced", "0"), ("fixed", "2.32.0")]]
    assert affected_by("pypi", None, rng) is None
    assert affected_by("composer", "1.0", rng) is None
    assert affected_by("pypi", "2.0", [[("introduced", "0"), ("fixed", "garbage!")]]) is None
    assert affected_by("pypi", "2.0") is None  # neither ranges nor versions
    # The schema requires introduced: a range without one claims nothing.
    assert affected_by("npm", "3.0.0", [[("limit", "2.0.0")]]) is None
    # An explicit versions list decides on its own.
    assert affected_by("pypi", "2.0", versions=["2.0", "2.1"]) is True
    assert affected_by("pypi", "2.2", versions=["2.0", "2.1"]) is False


# -- OSV records ------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "vector", "score"),
    [
        ("CVSS_V3", "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8),
        ("CVSS_V3", "CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N", 6.1),
        ("CVSS_V3", "CVSS:3.0/AV:N/AC:H/PR:N/UI:N/S:U/C:H/I:N/A:N", 5.9),
        ("CVSS_V3", "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N", 0.0),
        ("CVSS_V2", "AV:N/AC:L/Au:N/C:P/I:P/A:P", 7.5),
        ("CVSS_V2", "AV:N/AC:M/Au:N/C:N/I:P/A:N", 4.3),
    ],
)
def test_cvss_base_scores(kind, vector, score):
    assert cvss_base_score(kind, vector) == score


def test_severity_precedence_and_labels():
    v3 = {
        "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}]
    }
    assert severity_from_osv(v3) == (9.8, "critical")
    assert severity_from_osv({"database_specific": {"severity": "MODERATE"}}) == (None, "medium")
    assert severity_from_osv({"severity": [{"type": "CVSS_V3", "score": "junk"}]}) == (
        None,
        "unknown",
    )


#: Records as OSV serves them (trimmed to the fields read): Go vulndb records
#: with no severity, the CVE and Bitnami records they name as aliases, and a
#: GHSA record GitHub rated LOW whose CVE alias NVD scores 9.8.
_ALIAS_RECORDS = {
    r["id"]: r
    for r in json.loads(
        (
            Path(__file__).resolve().parents[2] / "fixtures" / "advisories" / "osv-aliases.json"
        ).read_text(encoding="utf-8")
    )
}


def test_a_record_without_severity_takes_its_aliases():
    rec = _ALIAS_RECORDS
    assert severity_from_osv(rec["GO-2026-6810"]) == (None, "unknown")
    # The CVE alias's CVSS 3.1 vector.
    assert severity_from_osv(rec["GO-2026-6810"], [rec["CVE-2026-116587"]]) == (7.5, "high")
    # No vector anywhere: the alias's label.
    assert severity_from_osv(rec["GO-2026-7051"], [rec["BIT-golang-2026-97044"]]) == (None, "high")
    # A score from any alias outranks a label from another; the highest score wins.
    assert severity_from_osv(
        rec["GO-2026-7051"],
        [rec["BIT-golang-2026-97044"], rec["CVE-2026-116587"], rec["CVE-2023-42282"]],
    ) == (9.8, "critical")
    # A malformed alias is read as having nothing to lend.
    assert severity_from_osv(rec["GO-2026-7051"], [{"id": "X", "severity": 123}, "junk"]) == (
        None,
        "unknown",
    )
    assert severity_from_osv(rec["GO-2026-5932"], ()) == (None, "unknown")


def test_a_zero_alias_score_does_not_hide_a_label_or_group_score():
    rec = _ALIAS_RECORDS
    zero = {
        "id": "CVE-2026-0000",
        "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N"}],
    }
    labelled = rec["BIT-golang-2026-97044"]
    assert severity_from_osv(rec["GO-2026-7051"], [zero, labelled]) == (None, "high")
    assert severity_from_osv(rec["GO-2026-7051"], [zero], 9.8) == (9.8, "critical")


def test_a_group_score_outranks_an_aliases_label_but_not_its_score():
    rec = _ALIAS_RECORDS
    labelled, scored = rec["BIT-golang-2026-97044"], rec["CVE-2026-116587"]
    assert severity_from_osv(rec["GO-2026-7051"], [labelled], 9.8) == (9.8, "critical")
    assert severity_from_osv(rec["GO-2026-7051"], [labelled, scored], 9.8) == (7.5, "high")
    # The record's own label still outranks the group score; a bad group score is ignored.
    assert severity_from_osv(rec["GHSA-78xj-cgh5-2h22"], [], 9.8) == (None, "low")
    assert severity_from_osv(rec["GO-2026-7051"], [labelled], 0.0) == (None, "high")


def test_a_records_own_label_outranks_an_aliases_score():
    rec = _ALIAS_RECORDS
    # GitHub rated this disputed CVE low; NVD's 9.8 does not override it.
    assert severity_from_osv(rec["GHSA-78xj-cgh5-2h22"], [rec["CVE-2023-42282"]]) == (None, "low")
    assert severity_from_osv(rec["CVE-2023-42282"], [rec["GHSA-78xj-cgh5-2h22"]]) == (
        9.8,
        "critical",
    )


def test_a_record_list_lends_severity_between_aliases():
    doc = parse_document(list(_ALIAS_RECORDS.values()))
    by_pkg = {(m.name, a.id): a for m in doc.mentions for a in m.advisories if m.ecosystem == "go"}
    assert by_pkg[("github.com/go-jose/go-jose/v4", "GO-2026-6810")].severity == "high"
    assert by_pkg[("github.com/go-jose/go-jose/v4", "GO-2026-6810")].score == 7.5
    assert by_pkg[("golang.org/x/net", "GO-2026-7051")].severity == "high"
    assert by_pkg[("golang.org/x/crypto", "GO-2026-5932")].severity is None
    # One record alone borrows nothing.
    (alone,) = [
        a
        for m in parse_document(_ALIAS_RECORDS["GO-2026-7051"]).mentions
        for a in m.advisories
        if m.name == "golang.org/x/net"
    ]
    assert alone.severity is None
    # A repeated id lends from whichever copy has a severity, in either order.
    bare = {"id": "CVE-2026-116587", "aliases": ["GO-2026-6810"], "affected": []}
    for records in (
        [_ALIAS_RECORDS["GO-2026-6810"], _ALIAS_RECORDS["CVE-2026-116587"], bare],
        [_ALIAS_RECORDS["GO-2026-6810"], bare, _ALIAS_RECORDS["CVE-2026-116587"]],
    ):
        (go,) = [
            a
            for m in parse_document(records).mentions
            if m.name == "github.com/go-jose/go-jose/v4"
            for a in m.advisories
        ]
        assert go.severity == "high"


def test_go_fixes_are_spelled_for_go_get():
    rec = _ALIAS_RECORDS
    assert (
        extract_fixed_version(rec["GO-2026-7051"], "pkg:golang/golang.org/x/net@0.62.0", "0.62.0")
        == "v0.64.0"
    )
    # The Go distribution's own versions take no "v".
    assert (
        extract_fixed_version(rec["GO-2026-7051"], "pkg:golang/stdlib@1.27.3", "1.27.3") == "1.27.5"
    )
    assert pick_fixed("go", ["0.64.0"], "v0.62.0") == "v0.64.0"
    assert pick_fixed("go", ["1.27.5"], "1.27.3") == "1.27.5"  # no package named: as installed
    assert pick_fixed("go", ["v1.27.5"], "1.27.3", package="stdlib") == "1.27.5"
    assert pick_fixed("npm", ["1.2.9"], "1.2.5", package="lodash") == "1.2.9"
    pseudo = extract_fixed_version(
        rec["GO-2026-5932"], "pkg:golang/golang.org/x/crypto@v0.58.0", "v0.58.0"
    )
    # Still installable with go get when no release list is known.
    assert pseudo == "v0.58.1-0.20261009181718-2f1f834330b2"


def test_affected_imports_and_fixed_version_for_a_purl():
    vuln = {
        "affected": [
            {
                "package": {"purl": "pkg:golang/golang.org/x/net"},
                "ecosystem_specific": {
                    "imports": [{"path": "golang.org/x/net/html", "symbols": ["Parse", "Parse"]}]
                },
                "ranges": [
                    {"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "0.9.0"}]},
                    {"type": "SEMVER", "events": [{"introduced": "0.10.0"}, {"fixed": "0.17.0"}]},
                ],
            },
            {
                "package": {"purl": "pkg:golang/other"},
                "ecosystem_specific": {"imports": [{"path": "x"}]},
            },
        ]
    }
    assert extract_affected_imports(vuln, "pkg:golang/golang.org/x/net@v0.8.0") == {
        "paths": ["golang.org/x/net/html"],
        "symbols": ["Parse"],
    }
    assert extract_affected_imports({"affected": [{}]}, "pkg:pypi/x") is None
    # SemVer order, not PEP 440: 0.17.0 is the fix above 0.12.0.
    # Go module versions carry a "v"; OSV writes them without one.
    assert (
        extract_fixed_version(vuln, "pkg:golang/golang.org/x/net@v0.12.0", "v0.12.0") == "v0.17.0"
    )
    assert pick_fixed("npm", ["1.2.10", "1.2.9"], "1.2.5") == "1.2.9"
    assert pick_fixed("npm", ["1.2.9"], "1.3.0") is None  # no fix above it
    assert pick_fixed("npm", [], "1.0.0") is None


def test_alias_dedupe_keeps_the_scored_ghsa():
    pysec = {"id": "PYSEC-2018-28", "aliases": ["CVE-2018-18074"]}
    ghsa = {
        "id": "GHSA-x84v",
        "aliases": ["CVE-2018-18074"],
        "severity": [{"type": "CVSS_V3", "score": "x"}],
    }
    other = {"id": "GHSA-none"}
    assert [v["id"] for v in dedupe_by_alias([pysec, other, ghsa])] == ["GHSA-x84v", "GHSA-none"]


_RECORD = {
    "id": "GHSA-9wx4-h78v-vm56",
    "aliases": ["CVE-2024-35195"],
    "summary": "verify=False persists",
    "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:L/AC:H/PR:H/UI:R/S:U/C:H/I:H/A:N"}],
    "affected": [
        {
            "package": {"ecosystem": "PyPI", "name": "Requests"},
            "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "2.32.0"}]}],
            "database_specific": {"symbols": ["Session.request"]},
        },
        {
            "package": {"ecosystem": "PyPI", "name": "requests"},
            "ranges": [{"type": "GIT", "repo": "x", "events": [{"introduced": "abc"}]}],
        },
    ],
}


def test_a_record_keeps_severity_symbols_ranges_and_fixes():
    (m,) = parse_document(_RECORD).mentions  # two entries, one package
    (a,) = m.advisories
    assert (a.severity, a.score) == ("medium", 5.6)
    assert a.affected == (AffectedImport("", ("Session.request",)),)
    assert a.affected_symbols == ("Session.request",) and a.affected_paths == ()
    assert a.fixed == ("2.32.0",)
    # The GIT-only entry leaves an empty range: past the fix stays undecided.
    assert a.ranges == ((("introduced", "0"), ("fixed", "2.32.0")), ())
    assert a.affects("pypi", "2.31.0") is True and a.affects("pypi", "2.32.0") is None


def test_a_git_only_entry_keeps_the_advisory_undecided():
    rec = {
        "id": "X-2",
        "affected": [
            {
                "package": {"ecosystem": "PyPI", "name": "pkg"},
                "ranges": [
                    {"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "1.0"}]}
                ],
            },
            {
                "package": {"ecosystem": "PyPI", "name": "pkg"},
                "ranges": [{"type": "GIT", "repo": "r", "events": [{"introduced": "abc"}]}],
            },
        ],
    }
    (m,) = parse_document(rec).mentions
    assert m.advisories[0].affects("pypi", "2.0") is None
    assert m.advisories[0].affects("pypi", "0.5") is True


def test_cvss_v2_tops_out_at_high_and_empty_ids_are_refused():
    v2 = {"severity": [{"type": "CVSS_V2", "score": "AV:N/AC:L/Au:N/C:C/I:C/A:C"}]}
    assert severity_from_osv(v2) == (10.0, "high")
    assert parse_document({"id": "", "affected": [{"package": {"name": "x"}}]}).mentions == ()


def test_records_without_symbols_claim_none():
    rec = {"id": "X-1", "affected": [{"package": {"ecosystem": "npm", "name": "lodash"}}]}
    (m,) = parse_document(rec).mentions
    assert m.advisories[0].affected == () and m.advisories[0].affected_symbols == ()


def test_scanner_output_takes_full_records_and_group_scores():
    doc = parse_document(
        {
            "results": [
                {
                    "packages": [
                        {
                            "package": {
                                "name": "requests",
                                "version": "2.31.0",
                                "ecosystem": "PyPI",
                            },
                            "vulnerabilities": [
                                _RECORD,
                                {"id": "PYSEC-2024-1", "aliases": ["CVE-2024-35195"]},
                            ],
                            "groups": [{"ids": ["PYSEC-2024-1"], "max_severity": "7.5"}],
                        }
                    ]
                }
            ]
        }
    )
    (m,) = doc.mentions
    by_id = {a.id: a for a in m.advisories}
    assert by_id["PYSEC-2024-1"].score == 7.5 and by_id["PYSEC-2024-1"].severity == "high"
    assert by_id["GHSA-9wx4-h78v-vm56"].fixed == ("2.32.0",)
    # One CVE, two records: the merge keeps one.
    (pkg,) = merge_mentions(doc.mentions)
    assert len(pkg.advisories) == 1


def test_scanner_group_score_outranks_an_aliases_label():
    entry = {
        "package": {"name": "golang.org/x/net", "version": "v0.1.0", "ecosystem": "Go"},
        "vulnerabilities": [
            {"id": "GO-1", "aliases": ["BIT-1"]},
            {"id": "BIT-1", "aliases": ["GO-1"], "database_specific": {"severity": "High"}},
        ],
        "groups": [{"ids": ["GO-1", "BIT-1"], "max_severity": "9.8"}],
    }
    (m,) = parse_document({"results": [{"packages": [entry]}]}).mentions
    go = next(a for a in m.advisories if a.id == "GO-1")
    assert (go.score, go.severity) == (9.8, "critical")


def test_cyclonedx_dependency_graph_marks_direct_and_transitive():
    doc = parse_document(
        {
            "bomFormat": "CycloneDX",
            "metadata": {"component": {"bom-ref": "app"}},
            "components": [
                {"name": "a", "purl": "pkg:npm/a@1.0.0", "bom-ref": "a"},
                {"name": "b", "purl": "pkg:npm/b@1.0.0", "bom-ref": "b"},
                {"name": "c", "purl": "pkg:npm/c@1.0.0", "bom-ref": "c"},
            ],
            "dependencies": [{"ref": "app", "dependsOn": ["a"]}, {"ref": "a", "dependsOn": ["b"]}],
        }
    )
    assert [(m.name, m.direct) for m in doc.mentions] == [("a", True), ("b", False), ("c", None)]
    # Without the application in the graph, nothing is guessed.
    no_root = parse_document(
        {
            "bomFormat": "CycloneDX",
            "metadata": {"component": {"bom-ref": "app"}},
            "components": [{"name": "a", "purl": "pkg:npm/a@1.0.0", "bom-ref": "a"}],
            "dependencies": [{"ref": "a", "dependsOn": ["b"]}],
        }
    )
    assert [m.direct for m in no_root.mentions] == [None]


def test_the_file_source_hashes_what_it_read(tmp_path):
    f = tmp_path / "osv.json"
    f.write_text(json.dumps(_RECORD), encoding="utf-8")
    import hashlib

    assert FileAdvisorySource().read(str(f)).sha256 == hashlib.sha256(f.read_bytes()).hexdigest()


# -- the join and the stored document ---------------------------------------


def _write(tmp_path, data, name="in.json"):
    f = tmp_path / name
    f.write_text(json.dumps(data), encoding="utf-8")
    return str(f)


async def test_raw_records_are_evaluated_against_exact_pins(session, tmp_path):  # noqa: F811
    # requests is declared ">=2.31" (a range); PyYAML is pinned at 6.0 and 6.0.1.
    yaml_old = {
        "id": "YAML-OLD",
        "affected": [{"package": {"ecosystem": "PyPI", "name": "pyyaml"},
                      "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "5.4"}]}]}],
    }  # fmt: skip
    yaml_new = {
        "id": "YAML-NEW",
        "affected": [{"package": {"ecosystem": "PyPI", "name": "pyyaml"},
                      "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "6.0.1"}, {"fixed": "6.0.2"}]}]}],
    }  # fmt: skip
    result = await join_usage(
        session, REPO, tmp_path, _write(tmp_path, [_RECORD, yaml_old, yaml_new])
    )
    rows = {r["name"].lower(): r for r in result["matched"]}
    (req,) = rows["requests"]["advisories"]
    assert req["affected"] is None and req["basis"] == "declared_range"
    assert req["severity"] == "medium" and req["fixed"] == ["2.32.0"]
    assert req["affected_symbols"] == ["Session.request"]
    yaml = rows["pyyaml"]
    assert [a["id"] for a in yaml["advisories"]] == ["YAML-NEW"]
    assert yaml["advisories"][0]["affected"] is True
    assert yaml["advisories"][0]["version"] == "6.0.1" and yaml["advisories"][0]["fix"] == "6.0.2"
    assert yaml["not_affected"] == [{"id": "YAML-OLD", "version": "6.0"}]


async def test_an_alias_pin_counts_as_a_pin_of_its_registry_package(session, tmp_path):  # noqa: F811
    from repowise.core.persistence.models import ExternalSystem

    session.add_all([
        ExternalSystem(id=10, repository_id=REPO, name="pg", ecosystem="npm",
                       version="8.11.0", declared_in="package.json"),
        ExternalSystem(id=11, repository_id=REPO, name="db", package="pg", ecosystem="npm",
                       version="npm:pg@8.11.0", declared_in="web/package.json"),
    ])  # fmt: skip
    await session.commit()
    old = {
        "id": "PG-OLD",
        "affected": [{"package": {"ecosystem": "npm", "name": "pg"},
                      "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "8.0.0"}]}]}],
    }  # fmt: skip
    result = await join_usage(session, REPO, tmp_path, _write(tmp_path, [old]))
    (pg,) = [r for r in result["matched"] if r["name"] == "pg"]
    assert "advisories" not in pg
    assert pg["not_affected"] == [{"id": "PG-OLD", "version": "8.11.0"}]


async def test_an_alias_is_not_judged_by_its_manifest_key(session, tmp_path):  # noqa: F811
    from repowise.core.persistence.models import ExternalSystem

    session.add_all([
        ExternalSystem(id=10, repository_id=REPO, name="db", package="pg", ecosystem="npm",
                       version="npm:pg@8.11.0", declared_in="web/package.json"),
        ExternalSystem(id=11, repository_id=REPO, name="db", ecosystem="npm",
                       version="1.0.0", declared_in="tools/package.json"),
    ])  # fmt: skip
    await session.commit()
    new = {
        "id": "DB-NEW",
        "affected": [{"package": {"ecosystem": "npm", "name": "db"},
                      "ranges": [{"type": "SEMVER", "events": [{"introduced": "2.0.0"}]}]}],
    }  # fmt: skip
    result = await join_usage(session, REPO, tmp_path, _write(tmp_path, [new]))
    (db,) = result["matched"]
    assert "advisories" not in db
    assert db["not_affected"] == [{"id": "DB-NEW", "version": "1.0.0"}]


async def test_maven_and_nuget_pins_are_evaluated(session, tmp_path):  # noqa: F811
    from repowise.core.persistence.models import ExternalSystem

    log4j, gson = "org.apache.logging.log4j:log4j-core", "com.google.code.gson:gson"
    session.add_all([
        ExternalSystem(id=10, repository_id=REPO, name=log4j, ecosystem="maven",
                       version="2.14.1", declared_in="api/pom.xml"),
        # Gradle may raise a bare version, so it stays undecided.
        ExternalSystem(id=11, repository_id=REPO, name=gson, ecosystem="maven",
                       version="2.8.5", declared_in="worker/build.gradle"),
        ExternalSystem(id=12, repository_id=REPO, name="Newtonsoft.Json", ecosystem="nuget",
                       version="13.0.1", declared_in="src/Api/Api.csproj"),
    ])  # fmt: skip
    await session.commit()

    def record(rid, eco, name, introduced, fixed):
        return {"id": rid, "affected": [{"package": {"ecosystem": eco, "name": name},
                "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": introduced}, {"fixed": fixed}]}]}]}  # fmt: skip

    result = await join_usage(session, REPO, tmp_path, _write(tmp_path, [
        record("LOG4SHELL", "Maven", log4j, "2.0-beta9", "2.15.0"),
        record("GSON-OLD", "Maven", gson, "0", "2.8.9"),
        record("NJ-OLD", "NuGet", "Newtonsoft.Json", "0", "13.0.1"),
    ]))  # fmt: skip
    rows = {r["name"]: r for r in result["matched"]}
    (hit,) = rows[log4j]["advisories"]
    assert hit["affected"] is True and hit["basis"] == "declared_pin"
    assert hit["version"] == "2.14.1" and hit["fix"] == "2.15.0"
    (open_,) = rows[gson]["advisories"]
    assert open_["affected"] is None and open_["basis"] == "declared_range"
    assert rows["Newtonsoft.Json"]["not_affected"] == [{"id": "NJ-OLD", "version": "13.0.1"}]


async def test_scanner_matches_stand_and_carry_the_fix(session, tmp_path):  # noqa: F811
    scanner = {"results": [{"packages": [{
        "package": {"name": "requests", "version": "2.31.0", "ecosystem": "PyPI"},
        "vulnerabilities": [_RECORD],
    }]}]}  # fmt: skip
    result = await join_usage(session, REPO, tmp_path, _write(tmp_path, scanner))
    (adv,) = result["matched"][0]["advisories"]
    assert adv["affected"] is True and adv["basis"] == "document" and adv["fix"] == "2.32.0"
    assert result["stored"] is False


async def test_import_stores_the_document_and_replaces_the_last(session, tmp_path):  # noqa: F811
    assert await load_advisories(session, REPO) is None
    scanner = {"results": [{"packages": [
        {"package": {"name": "requests", "version": "2.31.0", "ecosystem": "PyPI"}, "vulnerabilities": [_RECORD]},
        {"package": {"name": "left-pad", "version": "1.3.0", "ecosystem": "npm"}},
    ]}]}  # fmt: skip
    path = _write(tmp_path, scanner)
    result = await join_usage(session, REPO, tmp_path, path, store=True)
    stored = await load_advisories(session, REPO)
    assert stored is not None and stored.sha256 == result["sha256"] and stored.format == "osv"
    assert stored.source == path
    req = stored.get("pypi", "Requests")
    assert req is not None and req.versions == ("2.31.0",)
    (a,) = req.advisories
    assert isinstance(a, Advisory) and a.severity == "medium" and a.fixed == ("2.32.0",)
    assert a.affected == (AffectedImport("", ("Session.request",)),)
    assert a.affects("pypi", "2.31.0") is True
    # Named with no advisory: scanned, nothing found.
    pad = stored.get("npm", "left-pad")
    assert pad is not None and pad.advisories == ()
    assert stored.get("npm", "lodash") is None
    narrowed = await load_advisories(session, REPO, packages=[("npm", "left-pad")])
    assert [p.name for p in narrowed.packages] == ["left-pad"]

    await join_usage(
        session, REPO, tmp_path, _write(tmp_path, [_RECORD], "second.json"), store=True
    )
    again = await load_advisories(session, REPO)
    assert [p.name for p in again.packages] == ["Requests"] and again.sha256 != stored.sha256
    # A document naming nothing leaves the stored one in place.
    empty = await join_usage(
        session, REPO, tmp_path, _write(tmp_path, {"vulns": []}, "e.json"), store=True
    )
    assert empty["stored"] is False
    assert (await load_advisories(session, REPO)).sha256 == again.sha256


def test_records_for_one_cve_collapse_and_keep_every_range():
    a = Advisory("GHSA-a", ("CVE-1",), ranges=((("introduced", "0"), ("fixed", "1.0")),))
    b = Advisory("PYSEC-b", ("CVE-2",))
    c = Advisory("PYSEC-c", ("CVE-1", "CVE-2"), ranges=((("introduced", "2.0"), ("fixed", "2.1")),))
    from repowise.core.inventory.advisories import PackageMention

    (pkg,) = merge_mentions([PackageMention("x", "pypi", None, (a, b, c))])
    (merged,) = pkg.advisories  # linked through c
    assert merged.id == "GHSA-a"
    assert merged.affects("pypi", "2.0.5") is True and merged.affects("pypi", "1.5") is False


def test_unknown_order_gives_a_fix_only_when_there_is_one():
    assert pick_fixed("composer", ["1.9.1", "2.0.5"], "2.1.0") is None
    assert pick_fixed("composer", ["2.0"], "1.5") == "2.0"


def test_maven_and_nuget_fixes_pick_the_smallest_above():
    assert pick_fixed("maven", ["2.12.2", "2.3.1", "2.15.0"], "2.14.1") == "2.15.0"
    assert pick_fixed("maven", ["2.17.1"], "2.17.1") is None
    assert pick_fixed("nuget", ["13.0.1", "12.0.4"], "12.0.3") == "12.0.4"


@pytest.mark.parametrize("version", ["@project.version@", "1.0-@build.number@", "${spring.version}", "$(SpringVersion)"])
def test_a_build_placeholder_is_no_version(version):
    for doc in (
        {"bomFormat": "CycloneDX", "components": [{"name": "spring-web", "version": version}]},
        {"results": [{"packages": [{"package": {"name": "g:a", "version": version, "ecosystem": "Maven"}}]}]},
    ):
        assert [m.version for m in parse_document(doc).mentions] == [None]


def test_a_placeholder_gives_way_to_the_purl_version():
    component = {"name": "x", "version": "${v}", "purl": "pkg:maven/g/x@1.2.3"}
    doc = parse_document({"bomFormat": "CycloneDX", "components": [component]})
    assert doc.mentions[0].version == "1.2.3"


async def test_an_advisory_on_a_placeholder_version_is_undecided(session, tmp_path):  # noqa: F811
    package = {"name": "requests", "version": "@requests.version@", "ecosystem": "PyPI"}
    path = tmp_path / "scan.json"
    path.write_text(
        json.dumps({"results": [{"packages": [{"package": package, "vulnerabilities": [{"id": "GHSA-x"}]}]}]}),
        encoding="utf-8",
    )
    result = await join_usage(session, REPO, tmp_path, str(path))
    (advisory,) = result["matched"][0]["advisories"]
    assert advisory["affected"] is None
