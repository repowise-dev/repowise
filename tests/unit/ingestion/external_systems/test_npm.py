"""Tests for the npm package.json parser."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from repowise.core.ingestion.external_systems import (
    affects_packages,
    extract_external_systems,
    is_manifest_path,
    npm,
)


def _write(tmp_path: Path, rel: str, data: dict) -> Path:
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def test_parses_dependencies_and_dev_dependencies(tmp_path):
    manifest = _write(
        tmp_path,
        "package.json",
        {
            "dependencies": {"react": "^18.0.0", "@aws-sdk/client-s3": "^3.0.0"},
            "devDependencies": {"vitest": "^1.0.0"},
        },
    )
    records = npm.parse(manifest, tmp_path)
    names = {r.name for r in records}
    assert names == {"react", "@aws-sdk/client-s3", "vitest"}

    react = next(r for r in records if r.name == "react")
    assert react.version == "^18.0.0"
    assert react.is_dev_dep is False
    assert react.category == "framework"
    assert react.ecosystem == "npm"

    aws = next(r for r in records if r.name == "@aws-sdk/client-s3")
    assert aws.category == "service"

    vitest = next(r for r in records if r.name == "vitest")
    assert vitest.is_dev_dep is True
    assert vitest.category == "tool"


def test_a_peer_dependency_also_in_dev_is_not_dev(tmp_path):
    # A library develops against the peer it asks its users for.
    manifest = _write(
        tmp_path,
        "package.json",
        {
            "peerDependencies": {"react": ">=18"},
            "devDependencies": {"react": "^19.0.0", "vitest": "^1.0.0"},
        },
    )
    records = {r.name: r for r in npm.parse(manifest, tmp_path)}
    assert (records["react"].version, records["react"].is_dev_dep) == (">=18", False)
    assert records["vitest"].is_dev_dep is True


def test_io_kind_is_wired_through_the_parser(tmp_path):
    manifest = _write(
        tmp_path,
        "package.json",
        {
            "dependencies": {
                "axios": "^1.0.0",
                "@prisma/client": "^5.0.0",
                "react": "^18.0.0",
            },
        },
    )
    records = {r.name: r for r in npm.parse(manifest, tmp_path)}
    assert records["axios"].io_kind == "network"
    assert records["@prisma/client"].io_kind == "db"
    # An untyped dependency carries None, not a guess.
    assert records["react"].io_kind is None


def test_handles_malformed_json_without_raising(tmp_path):
    p = tmp_path / "package.json"
    p.write_text("{ not valid", encoding="utf-8")
    assert npm.parse(p, tmp_path) == []


def test_skips_workspace_members(tmp_path):
    # Root manifest declares workspaces + a "dep" that is actually a workspace.
    _write(
        tmp_path,
        "packages/core/package.json",
        {"name": "@org/core"},
    )
    root = _write(
        tmp_path,
        "package.json",
        {
            "workspaces": ["packages/*"],
            "dependencies": {"@org/core": "workspace:*", "react": "^18"},
        },
    )
    records = npm.parse(root, tmp_path)
    names = {r.name for r in records}
    assert names == {"react"}


def test_declared_in_is_repo_relative_posix(tmp_path):
    nested = _write(
        tmp_path,
        "packages/web/package.json",
        {"dependencies": {"next": "^14"}},
    )
    records = npm.parse(nested, tmp_path)
    assert records[0].declared_in == "packages/web/package.json"


def test_local_protocol_versions_are_not_external(tmp_path):
    manifest = _write(
        tmp_path,
        "package.json",
        {
            "dependencies": {
                "@org/a": "workspace:^",
                "@org/b": "link:../b",
                "@org/c": "file:../c",
                "@org/d": "portal:../d",
                "react": "^18",
            },
        },
    )
    assert {r.name for r in npm.parse(manifest, tmp_path)} == {"react"}


_CATALOG_YAML = """
catalog:
  react: ^18.3.1
  db: npm:pg@^8.11.0
catalogs:
  next:
    react: ^19.0.0
"""


def _catalog_member(tmp_path: Path) -> dict[str, str | None]:
    _write(
        tmp_path,
        "packages/web/package.json",
        {
            "dependencies": {"react": "catalog:", "db": "catalog:default", "zod": "^3"},
            "devDependencies": {"vite": "catalog:"},
        },
    )
    _write(tmp_path, "packages/next/package.json", {"dependencies": {"react": "catalog:next"}})
    return {
        f"{r.declared_in.split('/')[1]} {r.package or r.name}": r.version
        for r in extract_external_systems(tmp_path)
    }


@pytest.mark.parametrize("filename", ["pnpm-workspace.yaml", ".yarnrc.yml"])
def test_catalog_versions_come_from_the_workspace_file(tmp_path, filename):
    (tmp_path / filename).write_text(_CATALOG_YAML, encoding="utf-8")
    assert _catalog_member(tmp_path) == {
        "web react": "^18.3.1",
        "web pg": "npm:pg@^8.11.0",
        "web zod": "^3",
        # In no catalog: kept as the manifest writes it.
        "web vite": "catalog:",
        "next react": "^19.0.0",
    }


@pytest.mark.parametrize("nested", [True, False])
def test_catalog_versions_come_from_a_bun_root_manifest(tmp_path, nested):
    catalogs = yaml.safe_load(_CATALOG_YAML)
    globs = {"packages": ["packages/*"]}
    root = {"workspaces": {**globs, **catalogs}} if nested else {"workspaces": globs, **catalogs}
    _write(tmp_path, "package.json", root)
    versions = _catalog_member(tmp_path)
    assert (versions["web react"], versions["next react"]) == ("^18.3.1", "^19.0.0")


def test_an_unquoted_catalog_version_is_kept_as_written(tmp_path):
    (tmp_path / "pnpm-workspace.yaml").write_text(
        "catalog:\n  react: 18\n  vite: 5.10\n", encoding="utf-8"
    )
    versions = _catalog_member(tmp_path)
    assert (versions["web react"], versions["web vite"]) == ("18", "5.10")


def test_an_unreadable_workspace_file_leaves_the_catalog_reference(tmp_path):
    (tmp_path / "pnpm-workspace.yaml").write_text("catalog: [", encoding="utf-8")
    assert _catalog_member(tmp_path)["web react"] == "catalog:"


@pytest.mark.parametrize("filename", ["pnpm-workspace.yaml", ".yarnrc.yml", "package.json"])
def test_a_link_that_leaves_the_repository_gives_no_catalog(tmp_path, filename):
    outside, repo = tmp_path / "outside", tmp_path / "repo"
    outside.mkdir()
    repo.mkdir()
    (outside / filename).write_text('{"catalog": {"react": "^18.3.1"}}', encoding="utf-8")
    try:
        (repo / filename).symlink_to(outside / filename)
    except OSError:
        pytest.skip("this machine makes no symlinks")
    assert _catalog_member(repo)["web react"] == "catalog:"


def test_a_catalog_edit_refreshes_the_packages():
    for name in ("pnpm-workspace.yaml", ".yarnrc.yml"):
        assert affects_packages(name)
        assert not is_manifest_path(name)


def test_pnpm_workspace_deps_not_external(tmp_path):
    # A member three levels down depends on a sibling by plain version: only
    # the root pnpm declaration can tell it is first-party.
    (tmp_path / "pnpm-workspace.yaml").write_text(
        "packages:\n  - 'packages/*'\n  - 'packages/providers/*'\n", encoding="utf-8"
    )
    _write(tmp_path, "package.json", {"name": "monorepo", "devDependencies": {"vitest": "^1"}})
    _write(tmp_path, "packages/core/package.json", {"name": "@org/core"})
    _write(
        tmp_path,
        "packages/providers/openai/package.json",
        {"name": "@org/openai", "dependencies": {"@org/core": "1.0.0", "zod": "^3"}},
    )
    names = {r.name for r in extract_external_systems(tmp_path)}
    assert names == {"vitest", "zod"}



def test_discovery_skips_manifests_git_ignores(tmp_path):
    """A manifest git status cannot see declares nothing: local worktrees, scratch dirs."""
    (tmp_path / ".gitignore").write_text(".claude/\nscratch.json\n", encoding="utf-8")
    (tmp_path / ".git" / "info").mkdir(parents=True)
    (tmp_path / ".git" / "info" / "exclude").write_text("local-stash/\n", encoding="utf-8")
    _write(tmp_path, "package.json", {"dependencies": {"react": "^18"}})
    _write(tmp_path, ".claude/worktrees/x/package.json", {"dependencies": {"lodash": "^4"}})
    _write(tmp_path, "local-stash/demo/package.json", {"dependencies": {"remotion": "^4"}})
    names = {r.name for r in extract_external_systems(tmp_path)}
    assert names == {"react"}


def test_alias_records_the_registry_package_and_classifies_by_it(tmp_path):
    manifest = _write(
        tmp_path,
        "package.json",
        {
            "dependencies": {
                "db": "npm:pg@^8.11.0",
                "errors": "npm:@sentry/node@^8.0.0",
                "latest": "npm:pg",
                "react": "^18.0.0",
            }
        },
    )
    by_name = {r.name: r for r in npm.parse(manifest, tmp_path)}

    # The manifest key stays the name: code imports the alias.
    assert by_name["db"].package == "pg"
    assert by_name["db"].io_kind == "db"
    assert by_name["errors"].package == "@sentry/node"
    assert by_name["errors"].category == "service"
    assert by_name["latest"].package == "pg"
    assert by_name["react"].package is None


def test_one_unreadable_manifest_does_not_lose_the_others(tmp_path):
    broken = tmp_path / "broken" / "package.json"
    broken.parent.mkdir()
    broken.write_bytes(b'{"name": "caf\xe9"}')
    good = _write(tmp_path, "package.json", {"dependencies": {"react": "^19.0.0"}})

    records = npm.parse_many([broken, good], tmp_path)

    assert [r.name for r in records] == ["react"]
