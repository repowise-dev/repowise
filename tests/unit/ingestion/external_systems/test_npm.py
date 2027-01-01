"""Tests for the npm package.json parser."""

from __future__ import annotations

import json
from pathlib import Path

from repowise.core.ingestion.external_systems import extract_external_systems, npm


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
                "react": "^18",
            },
        },
    )
    assert {r.name for r in npm.parse(manifest, tmp_path)} == {"react"}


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
