"""C/C++ manifest dependencies through the shared extraction entry point."""

import json
from dataclasses import asdict
from pathlib import Path

import pytest

from repowise.core.ingestion.external_systems import (
    extract_external_systems,
    is_manifest_path,
    manifest_ecosystem,
    manifests_in,
)


def _extract(root: Path, filename: str, text: str):
    manifest = root / "native" / filename
    manifest.parent.mkdir(exist_ok=True)
    manifest.write_text(text, encoding="utf-8")
    return extract_external_systems(root, [manifest])


def test_vcpkg_reads_package_names_not_features(tmp_path):
    records = _extract(tmp_path, "vcpkg.json", json.dumps({
        "dependencies": ["sentry-native", "fmt", {"name": "curl", "features": ["ssl"]},
                         {"name": "zlib", "version>=": "1.3.1"},
                         {"name": "vcpkg-cmake", "host": True}],
        "features": {"tests": {"dependencies": ["gtest"]}},
        "overrides": [{"name": "not-a-dependency", "version": "1.0"}],
    }))
    assert [r.name for r in records] == ["sentry-native", "fmt", "curl", "zlib", "vcpkg-cmake"]
    assert all(r.ecosystem == "vcpkg" and r.declared_in == "native/vcpkg.json" for r in records)
    assert records[3].version == ">=1.3.1"
    assert [r.is_dev_dep for r in records] == [False, False, False, False, True]


def test_conan_reads_requirements_and_build_tools(tmp_path):
    records = _extract(tmp_path, "conanfile.txt", """
# No dependency outside a requirement section
ignored/1.0
[tool_requires]
fmt/10.2.1
cmake/3.27.0
[requires] # runtime libraries
sentry-native/0.7.11
fmt/10.2.1
zlib/[>=1.2 <2]@team/stable#revision1
libcurl/8.6.0 # explanatory comment
[build_requires]
ninja/1.11.1
[test_requires]
gtest/1.14.0
[generators]
CMakeDeps
[options]
another/1.0:shared=True
""")
    by_name = {r.name: r for r in records}
    assert set(by_name) == {"sentry-native", "fmt", "zlib", "libcurl", "cmake", "ninja", "gtest"}
    assert by_name["zlib"].version == "[>=1.2 <2]"
    assert all(r.ecosystem == "conan" and r.declared_in == "native/conanfile.txt" for r in records)
    assert {r.name for r in records if r.is_dev_dep} == {"cmake", "ninja", "gtest"}


@pytest.mark.parametrize(("filename", "ecosystem"), [("vcpkg.json", "vcpkg"),
                                                    ("conanfile.txt", "conan")])
def test_registered_for_discovery_and_manifest_queries(tmp_path, filename, ecosystem):
    manifest = tmp_path / filename
    manifest.write_text("{}" if ecosystem == "vcpkg" else "[requires]\n", encoding="utf-8")
    assert is_manifest_path(manifest)
    assert manifest_ecosystem(manifest) == ecosystem
    assert manifests_in(tmp_path, ecosystem) == [manifest]
    assert not is_manifest_path(tmp_path / "conanfile.py")


@pytest.mark.parametrize("document", ["{", "[]", '{"dependencies": null}',
                                      '{"dependencies": {"fmt": "1.0"}}'])
def test_malformed_vcpkg_returns_no_records(tmp_path, document):
    assert _extract(tmp_path, "vcpkg.json", document) == []


def test_invalid_entries_do_not_hide_valid_vcpkg_dependencies(tmp_path):
    records = _extract(tmp_path, "vcpkg.json", json.dumps({"dependencies": [
        None, 3, True, {}, {"features": ["ssl"]}, {"name": 5}, "", "fmt[core]",
        {"name": "bad-host", "host": "true"}, {"name": "bad-version", "version>=": 3}, "fmt",
    ]}))
    assert [r.name for r in records] == ["fmt"]


@pytest.mark.parametrize("host_first", [True, False])
def test_vcpkg_runtime_dependency_takes_precedence_over_host_tool(tmp_path, host_first):
    dependencies = [{"name": "fmt", "host": True}, {"name": "fmt", "version>=": "10.0"}]
    if not host_first:
        dependencies.reverse()
    records = _extract(tmp_path, "vcpkg.json", json.dumps({"dependencies": dependencies}))
    assert len(records) == 1
    assert records[0].name == "fmt"
    assert records[0].version == ">=10.0"
    assert not records[0].is_dev_dep


@pytest.mark.parametrize("document", ["fmt/1.0", "[requires\nfmt/1.0", "[generators]\nfmt/1.0",
                                      "[requires]\nmissing-version\n/1.0\nfmt/\n${name}/1.0"])
def test_malformed_conan_does_not_guess_dependencies(tmp_path, document):
    assert _extract(tmp_path, "conanfile.txt", document) == []


@pytest.mark.parametrize("filename", ["vcpkg.json", "conanfile.txt"])
def test_unreadable_and_non_utf8_manifests_are_skipped(tmp_path, filename):
    manifest = tmp_path / filename
    assert extract_external_systems(tmp_path, [manifest]) == []
    manifest.write_bytes(b"\xff\xfe\x00")
    assert extract_external_systems(tmp_path, [manifest]) == []


def test_discovery_preserves_existing_ecosystem_records(tmp_path):
    cmake = tmp_path / "CMakeLists.txt"
    cmake.write_text("find_package(fmt REQUIRED)\n", encoding="utf-8")
    before = [asdict(r) for r in extract_external_systems(tmp_path, [cmake])]
    (tmp_path / "vcpkg.json").write_text('{"dependencies": ["fmt"]}', encoding="utf-8")
    (tmp_path / "conanfile.txt").write_text("[requires]\nfmt/10.2.1\n", encoding="utf-8")
    after = extract_external_systems(tmp_path)
    assert [asdict(r) for r in after if r.ecosystem == "cmake"] == before
    assert {(r.name, r.ecosystem) for r in after} == {("fmt", "cmake"), ("fmt", "vcpkg"),
                                                               ("fmt", "conan")}
