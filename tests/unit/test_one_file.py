"""A file one step fails on costs that step that file, never the other files."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from repowise.core.analysis.dead_code.analyzer import DeadCodeAnalyzer
from repowise.core.analysis.health.duplication.detector import tokenize_entry
from repowise.core.analysis.security.scanner import scan_source, scan_source_map
from repowise.core.ingestion.dynamic_hints.node import NodeDynamicHints
from repowise.core.ingestion.external_systems.gradle import _catalog
from repowise.core.ingestion.framework_edges.aws_lambda import _sam_handlers
from repowise.core.ingestion.languages.apex_namespace import _read_manifest
from repowise.core.ingestion.languages.go_interface_satisfaction import (
    _extract_file_facts,
    _parse_go,
)
from repowise.core.ingestion.languages.perl_packages import scan_perl_file
from repowise.core.ingestion.resolvers.luau_config import _read_luaurc, build_rojo_index
from repowise.core.ingestion.resolvers.rust_workspace import _build_cargo_workspace_index
from repowise.core.ingestion.tsconfig_resolver import TsconfigResolver
from repowise.core.one_file import only_this_file
from repowise.core.pytest_roots import read_pytest_roots
from repowise.core.workspace.code_api import pypi_package_dirs
from repowise.core.workspace.extractors.openapi import OpenApiExtractor
from repowise.core.workspace.manifests import detect_package_dependencies_with_diagnostics


def _repo(root: Path, files: dict[str, str]) -> Path:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    return root


def test_a_failure_is_named_and_the_next_file_gets_its_turn() -> None:
    done = []
    with capture_logs() as logs:
        for path in ("a.py", "b.py"):
            with only_this_file("a step", path):
                if path == "a.py":
                    raise RecursionError("too deep")
                done.append(path)
    assert done == ["b.py"]
    assert [(x["step"], x["path"], x["reason"]) for x in logs] == [
        ("a step", "a.py", "RecursionError: too deep")
    ]


@pytest.mark.parametrize(
    "error",
    [MemoryError(), KeyboardInterrupt(), sqlite3.Error(), OperationalError("s", None, Exception())],
    ids=lambda e: type(e).__name__,
)
def test_what_no_file_causes_is_not_skipped(error: BaseException) -> None:
    with pytest.raises(type(error)), only_this_file("a step", "a.py"):
        raise error


def test_a_go_file_with_nul_bytes_has_clone_tokens() -> None:
    assert tokenize_entry("go", b"package p\n\0\0\0\nvar x = 1\n", "a.go", 5, 1000) is not None


def test_a_go_type_after_an_endless_sum_is_still_read() -> None:
    source = f"package p\nvar x = {'+'.join('1' * 6000)}\ntype T struct{{}}\n".encode()
    assert _extract_file_facts(_parse_go(source), source).type_kind == {"T": "concrete"}


def test_a_perl_package_with_an_endless_concatenation_is_still_read() -> None:
    source = f"package A;\nmy $x = {' . '.join(['1'] * 6000)};\n".encode()
    assert [p.name for p in scan_perl_file(source).packages] == ["A"]


def test_two_java_variables_set_from_each_other_end_the_search() -> None:
    body = 'var a = b.trim(); var b = a.trim(); s.executeQuery("SELECT * FROM t WHERE n = \'" + a + "\'");'
    source = f"class A {{ void f(java.sql.Statement s) throws Exception {{ {body} }} }}\n"
    scan_source("A.java", source, [])


def test_a_file_the_security_scan_fails_on_keeps_no_findings_and_the_others_theirs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def scan(path: str, *_: object, **__: object) -> list[dict]:
        if path == "a.py":
            raise RecursionError
        return [{"kind": "k", "severity": "high", "snippet": "", "line": 1}]

    monkeypatch.setattr("repowise.core.analysis.security.scanner.scan_source", scan)
    files = [
        SimpleNamespace(file_info=SimpleNamespace(path=p, abs_path=""), symbols=[])
        for p in ("a.py", "b.py")
    ]
    found, scanned = scan_source_map(files, {"a.py": b"", "b.py": b""})
    assert list(found) == ["b.py"]
    assert scanned == ["a.py", "b.py"]  # the stored findings of both are replaced


def test_a_file_too_deep_for_the_jsx_scan_has_no_guarded_renders() -> None:
    chain = "".join(f" else if (x === {n}) return {n};" for n in range(6000))
    source = f"function f(x) {{ if (x) return 1;{chain} }}".encode()
    analyzer = DeadCodeAnalyzer(None, source_map={"a.jsx": source})
    assert analyzer._guarded_renders("a.jsx") == []


@pytest.mark.parametrize(
    "manifest",
    [
        '[workspace]\nmembers = ["good"]\nexclude = ["/target", ""]\n',
        '[workspace]\nmembers = ["bad\\u0000dir", "good"]\n',
        'package = "x"\n[workspace]\nmembers = ["good"]\n',
        'dependencies = ["x"]\n[package]\nname = "x"\n[workspace]\nmembers = ["good"]\n',
        '[package]\nname = "x"\n[dependencies]\nx = {path = 1}\n[workspace]\nmembers = ["good"]\n',
        '[workspace]\nmembers = ["good"]\ndependencies = ["x"]\n',
    ],
    ids=["exclude", "nul-member", "package", "dependencies", "path", "workspace-dependencies"],
)
def test_a_cargo_manifest_of_another_shape_keeps_the_other_crates(
    tmp_path: Path, manifest: str
) -> None:
    good = '[package]\nname = "good"\n[dependencies]\nserde = {workspace = true}\n'
    repo = _repo(tmp_path, {"Cargo.toml": manifest, "good/Cargo.toml": good, "good/src/lib.rs": ""})
    index = _build_cargo_workspace_index(
        SimpleNamespace(repo_path=repo, path_set={"good/src/lib.rs"})
    )
    assert "good" in {crate.name for crate in index.crates}


@pytest.mark.parametrize(
    "bad",
    ['{"compilerOptions": {"baseUrl": 5}}', '{"compilerOptions": {"baseUrl": "a\\u0000"}}', "[]"],
)
def test_a_tsconfig_of_another_shape_keeps_the_other_aliases(tmp_path: Path, bad: str) -> None:
    good = '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}'
    files = {"bad/tsconfig.json": bad, "web/tsconfig.json": good, "web/src/db.ts": "", "web/a.ts": ""}
    repo = _repo(tmp_path, files)
    resolver = TsconfigResolver(repo, set(files))
    assert resolver.resolve("@/db", str(repo / "web" / "a.ts")) == "web/src/db.ts"


@pytest.mark.parametrize(
    "bad",
    [
        {"bad/package.json": "[]"},
        {"bad/package.json": '{"main": "./a\\u0000b"}'},
        {"bad/tsconfig.json": "[]"},
        {"bad/tsconfig.json": '{"compilerOptions": {"baseUrl": null, "paths": {"@/*": ["src/*"]}}}'},
    ],
    ids=["package", "nul-path", "tsconfig", "base-url"],
)
def test_a_node_manifest_of_another_shape_keeps_the_other_hints(
    tmp_path: Path, bad: dict[str, str]
) -> None:
    good = {"good/package.json": '{"main": "./index.js"}', "good/index.js": ""}
    edges = NodeDynamicHints().extract(_repo(tmp_path, {**bad, **good}))
    assert [(e.source, e.target) for e in edges] == [("good/package.json", "good/index.js")]


def test_node_configs_saved_with_a_byte_order_mark_are_read(tmp_path: Path) -> None:
    shared = "web/node_modules/shared"
    paths = '{"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}'
    files = {
        "app/tsconfig.json": f"\ufeff{paths}",
        "app/src/a.ts": "",
        "web/tsconfig.json": '{"extends": "shared"}',
        "web/a.ts": "",
        f"{shared}/package.json": '\ufeff{"tsconfig": "./base.json"}',
        f"{shared}/base.json": paths.replace("src/*", "../../src/*"),
        "web/src/db.ts": "",
    }
    repo = _repo(tmp_path, files)
    hints = NodeDynamicHints().extract(repo)
    assert ("app/tsconfig.json", "app/src") in {(e.source, e.target) for e in hints}
    resolver = TsconfigResolver(repo, {"web/a.ts", "web/src/db.ts"})
    assert resolver.resolve("@/db", str(repo / "web" / "a.ts")) == "web/src/db.ts"


def test_config_values_of_another_type_read_as_absent(tmp_path: Path) -> None:
    config = "[tool.pytest.ini_options]\ntestpaths = true\n"
    assert read_pytest_roots([("pyproject.toml", config)]).by_dir[""].testpaths == ()
    assert list(_sam_handlers({"Resources": {"A": {"Type": ["x"]}}})) == []
    assert pypi_package_dirs({"tool": {"poetry": {"packages": True}}}) == []
    files = {
        "gradle/libs.versions.toml": 'libraries = "x"\nbundles = "x"\n',
        "default.project.json": "[]",
        ".luaurc": "[]",
        "sfdx-project.json": (
            '{"packageDirectories": [{"path": "a", "dependencies": [{"package": null}]}]}'
        ),
    }
    repo = _repo(tmp_path, files)
    assert _catalog(repo) == ({}, {})
    assert build_rojo_index(repo) == {}
    assert _read_luaurc(repo / ".luaurc") == {}
    assert _read_manifest(repo / "sfdx-project.json", "").package_dirs == ("a",)


def test_an_openapi_server_with_a_placeholder_host_keeps_its_routes(tmp_path: Path) -> None:
    paths = "paths:\n  /orders:\n    get: {responses: {'200': {description: ok}}}\n"
    text = f"openapi: 3.0.0\nservers: [{{url: 'https://[your-domain]/api'}}]\n{paths}"
    found = OpenApiExtractor().extract(_repo(tmp_path, {"openapi.yaml": text}), "r", stats={})
    assert [c.contract_id for c in found] == ["http::GET::/orders"]


@pytest.mark.parametrize(
    "bad",
    [
        {"go.mod": b"module a\nreplace x =>\nreplace b => ../b\n"},
        {"go.mod": b"module a // caf\xe9\nreplace b => ../b\n"},
        {"Cargo.toml": b"dependencies = []\n", "go.mod": b"module a\nreplace b => ../b\n"},
    ],
    ids=["go-replace", "go-latin1", "cargo"],
)
def test_a_manifest_of_another_shape_keeps_the_links_between_repos(
    tmp_path: Path, bad: dict[str, bytes]
) -> None:
    _repo(tmp_path, {"b/go.mod": "module b\n"})
    (tmp_path / "a").mkdir()
    for path, text in bad.items():
        (tmp_path / "a" / path).write_bytes(text)
    repos = {name: tmp_path / name for name in ("a", "b")}
    links = detect_package_dependencies_with_diagnostics(repos)[0]
    assert [(link.source_repo, link.target_repo) for link in links] == [("a", "b")]
