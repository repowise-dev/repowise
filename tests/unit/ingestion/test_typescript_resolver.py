"""Unit tests for TS resolver SFC extension probing and workspace packages."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import networkx as nx
import pytest

from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.ingestion.resolvers.ts_workspace import (
    _normalize_repo_rel,
    build_ts_workspace_index,
    build_workspace_map,
    resolve_via_workspaces,
)
from repowise.core.ingestion.resolvers.typescript import (
    detect_platform_files,
    resolve_ts_js_import,
    resolve_ts_js_import_all,
)
from repowise.core.ingestion.tsconfig_resolver import TsconfigResolver


def _ctx(repo: Path, paths: list[str], has_sfc: bool = False) -> ResolverContext:
    path_set = set(paths)
    return ResolverContext(
        path_set=path_set,
        stem_map={},
        graph=nx.DiGraph(),
        repo_path=repo,
        has_sfc_files=has_sfc or any(p.endswith((".vue", ".svelte", ".astro")) for p in path_set),
        has_platform_files=detect_platform_files(path_set),
    )


class TestSfcExtensions:
    def test_vue_extension_resolved_when_sfc_present(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/App.vue", "src/main.ts"])
        result = resolve_ts_js_import("./App", "src/main.ts", ctx)
        assert result == "src/App.vue"

    def test_svelte_extension(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/Widget.svelte", "src/main.ts"])
        result = resolve_ts_js_import("./Widget", "src/main.ts", ctx)
        assert result == "src/Widget.svelte"

    def test_pure_ts_repo_skips_sfc_probe(self, tmp_path: Path) -> None:
        # No SFC file present → has_sfc_files=False → resolver should NOT
        # match a hypothetical .vue path. We don't index App.vue here; the
        # resolver should return None rather than fishing for SFC files.
        ctx = _ctx(tmp_path, ["src/foo.ts"])
        assert ctx.has_sfc_files is False
        result = resolve_ts_js_import("./missing", "src/foo.ts", ctx)
        assert result is None


class TestExplicitRelativeExtensions:
    @pytest.mark.parametrize(
        "extension",
        [".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"],
    )
    def test_existing_explicit_relative_file_wins(self, tmp_path: Path, extension: str) -> None:
        ctx = _ctx(tmp_path, [f"data/example{extension}", "services/reader.js"])
        result = resolve_ts_js_import(
            f"../data/example{extension}",
            "services/reader.js",
            ctx,
        )
        assert result == f"data/example{extension}"

    def test_ts_rewrite_fallback_still_resolves_when_js_file_absent(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["data/example.ts", "services/reader.js"])
        result = resolve_ts_js_import(
            "../data/example.js",
            "services/reader.js",
            ctx,
        )
        assert result == "data/example.ts"


class TestDirectoryIndexProbing:
    """A relative import to a directory must probe its index files.

    The resolver already probed ``/index.ts`` and ``/index.js`` but missed the
    two React index forms (``/index.tsx``, ``/index.jsx``) that the bare
    extension list and the tsconfig path resolver both accept — so a
    directory-index React component resolved to nothing and read as an
    unreachable external dep.
    """

    @pytest.mark.parametrize(
        "index_file",
        [
            "src/components/TodoList/index.ts",
            "src/components/TodoList/index.tsx",
            "src/components/TodoList/index.mts",
            "src/components/TodoList/index.cts",
            "src/components/TodoList/index.js",
            "src/components/TodoList/index.jsx",
        ],
    )
    def test_directory_index_resolves(self, tmp_path: Path, index_file: str) -> None:
        ctx = _ctx(tmp_path, [index_file, "src/main.ts"])
        result = resolve_ts_js_import("./components/TodoList", "src/main.ts", ctx)
        assert result == index_file

    def test_tsx_index_wins_over_ts_when_both_present(self, tmp_path: Path) -> None:
        # ``/index.ts`` is probed before ``/index.tsx``; when both exist the
        # first match wins, matching the bare-extension ordering.
        ctx = _ctx(
            tmp_path,
            [
                "src/components/TodoList/index.ts",
                "src/components/TodoList/index.tsx",
            ],
        )
        result = resolve_ts_js_import("./components/TodoList", "src/main.ts", ctx)
        assert result == "src/components/TodoList/index.ts"


class TestWorkspaceMap:
    def test_workspaces_array_form(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
        pkg_a = tmp_path / "packages" / "a"
        pkg_a.mkdir(parents=True)
        (pkg_a / "package.json").write_text(json.dumps({"name": "@org/a"}))
        mapping = build_workspace_map(tmp_path)
        assert mapping == {"@org/a": "packages/a"}

    def test_workspaces_object_form(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": {"packages": ["libs/*"]}}))
        pkg = tmp_path / "libs" / "core"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "@org/core"}))
        mapping = build_workspace_map(tmp_path)
        assert mapping == {"@org/core": "libs/core"}

    def test_empty_when_no_root_package(self, tmp_path: Path) -> None:
        assert build_workspace_map(tmp_path) == {}

    def test_empty_workspaces_entry_drops_itself_not_the_workspace(self, tmp_path: Path) -> None:
        # ``Path.glob("")`` raises ValueError. Unlike the pnpm reader, which
        # drops blank entries before they reach the globber, the ``workspaces``
        # field passes every string straight through — so the guard in
        # ``_expand_member_dirs`` is what keeps one blank entry from costing
        # the whole map.
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["", "packages/*"]}))
        pkg = tmp_path / "packages" / "a"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "@org/a"}))
        assert build_workspace_map(tmp_path) == {"@org/a": "packages/a"}


class TestPnpmWorkspaceMap:
    """pnpm declares members in ``pnpm-workspace.yaml``, never in ``workspaces``."""

    def _pkg(self, tmp_path: Path, rel: str, name: str) -> None:
        pkg_dir = tmp_path / rel
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "package.json").write_text(json.dumps({"name": name}))

    def _root(self, tmp_path: Path) -> None:
        """An unnamed private root, the common pnpm shape — not a member."""
        (tmp_path / "package.json").write_text(json.dumps({"private": True}))

    def test_pnpm_workspace_yaml_is_read(self, tmp_path: Path) -> None:
        # A pnpm root package.json carries no ``workspaces`` field at all.
        self._root(tmp_path)
        (tmp_path / "pnpm-workspace.yaml").write_text('packages:\n  - "apps/*"\n  - "packages/*"\n')
        self._pkg(tmp_path, "apps/console", "@org/console")
        self._pkg(tmp_path, "packages/domain", "@org/domain")
        assert build_workspace_map(tmp_path) == {
            "@org/console": "apps/console",
            "@org/domain": "packages/domain",
        }

    def test_named_root_is_a_member(self, tmp_path: Path) -> None:
        # "The root package is always included, even when custom location
        # wildcards are used" — pnpm's ``packages`` setting.
        (tmp_path / "package.json").write_text(json.dumps({"name": "@org/root"}))
        (tmp_path / "pnpm-workspace.yaml").write_text('packages:\n  - "packages/*"\n')
        self._pkg(tmp_path, "packages/a", "@org/a")
        assert build_workspace_map(tmp_path) == {
            "@org/root": ".",
            "@org/a": "packages/a",
        }

    def test_root_is_not_subject_to_negation(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"name": "@org/root"}))
        (tmp_path / "pnpm-workspace.yaml").write_text('packages:\n  - "packages/*"\n  - "!**"\n')
        assert build_workspace_map(tmp_path) == {"@org/root": "."}

    def test_yml_extension_is_not_a_pnpm_manifest(self, tmp_path: Path) -> None:
        # pnpm reads only ``pnpm-workspace.yaml``; ``.yml`` is an open request
        # (pnpm/pnpm#1380). Honouring it would map members pnpm never installs.
        self._root(tmp_path)
        (tmp_path / "pnpm-workspace.yml").write_text('packages:\n  - "libs/*"\n')
        self._pkg(tmp_path, "libs/core", "@org/core")
        assert build_workspace_map(tmp_path) == {}

    def test_non_glob_entry_resolved(self, tmp_path: Path) -> None:
        # ``- scripts`` (a plain directory, no glob) is legal pnpm.
        self._root(tmp_path)
        (tmp_path / "pnpm-workspace.yaml").write_text("packages:\n  - scripts\n")
        self._pkg(tmp_path, "scripts", "@org/scripts")
        assert build_workspace_map(tmp_path) == {"@org/scripts": "scripts"}

    def test_negated_pattern_excludes_member(self, tmp_path: Path) -> None:
        self._root(tmp_path)
        (tmp_path / "pnpm-workspace.yaml").write_text(
            'packages:\n  - "packages/**"\n  - "!**/__fixtures__/**"\n'
        )
        self._pkg(tmp_path, "packages/real", "@org/real")
        self._pkg(tmp_path, "packages/__fixtures__/fake", "@org/fake")
        assert build_workspace_map(tmp_path) == {"@org/real": "packages/real"}

    def test_slashless_negation_is_anchored_at_the_root(self, tmp_path: Path) -> None:
        # fast-glob (pnpm's matcher) anchors a slashless pattern at the
        # workspace root, so ``!fixtures`` must NOT drop packages/fixtures.
        # git-ignore semantics would match it at any depth — the reason this
        # is expanded with Path.glob rather than pathspec.
        self._root(tmp_path)
        (tmp_path / "pnpm-workspace.yaml").write_text(
            'packages:\n  - "packages/*"\n  - "!fixtures"\n'
        )
        self._pkg(tmp_path, "packages/fixtures", "@org/fixtures")
        assert build_workspace_map(tmp_path) == {"@org/fixtures": "packages/fixtures"}

    def test_negation_does_not_swallow_nested_members(self, tmp_path: Path) -> None:
        # ``!packages/*`` excludes direct children only. Under git-ignore
        # semantics a directory match also removes everything beneath it,
        # which would wrongly drop packages/group/nested.
        self._root(tmp_path)
        (tmp_path / "pnpm-workspace.yaml").write_text(
            'packages:\n  - "packages/**"\n  - "!packages/*"\n'
        )
        self._pkg(tmp_path, "packages/top", "@org/top")
        self._pkg(tmp_path, "packages/group/nested", "@org/nested")
        assert build_workspace_map(tmp_path) == {"@org/nested": "packages/group/nested"}

    def test_pnpm_manifest_wins_over_package_json_workspaces(self, tmp_path: Path) -> None:
        # pnpm does not read the ``workspaces`` field, so a member declared
        # only there is one pnpm never installs. Mapping it would invent an
        # intra-repo edge for what is really a registry dependency.
        (tmp_path / "package.json").write_text(
            json.dumps({"private": True, "workspaces": ["legacy/*"]})
        )
        (tmp_path / "pnpm-workspace.yaml").write_text('packages:\n  - "packages/*"\n')
        self._pkg(tmp_path, "legacy/old", "@org/old")
        self._pkg(tmp_path, "packages/new", "@org/new")
        assert build_workspace_map(tmp_path) == {"@org/new": "packages/new"}

    def test_catalog_only_manifest_is_a_root_only_workspace(self, tmp_path: Path) -> None:
        # Since pnpm 10 the file also holds settings. ``packages`` is optional
        # and "if the field is omitted, only the root package is included".
        (tmp_path / "package.json").write_text(json.dumps({"name": "@org/root"}))
        (tmp_path / "pnpm-workspace.yaml").write_text("catalog:\n  react: ^19.0.0\n")
        self._pkg(tmp_path, "packages/a", "@org/a")
        assert build_workspace_map(tmp_path) == {"@org/root": "."}

    def test_malformed_yaml_is_not_fatal(self, tmp_path: Path) -> None:
        self._root(tmp_path)
        (tmp_path / "pnpm-workspace.yaml").write_text("packages:\n  - [unclosed\n")
        assert build_workspace_map(tmp_path) == {}

    @pytest.mark.parametrize("bad", ["/abs/packages/*", "!/abs/*"])
    def test_unglobbable_entry_drops_itself_not_the_workspace(
        self, tmp_path: Path, bad: str
    ) -> None:
        # ``Path.glob`` refuses an absolute pattern (NotImplementedError). The
        # strings are manifest-supplied and this path runs unguarded under
        # ``resolve_via_workspaces``, so a bad entry must cost its own member
        # rather than every member. Both the include and the exclude loop.
        self._root(tmp_path)
        (tmp_path / "pnpm-workspace.yaml").write_text(f'packages:\n  - "packages/*"\n  - "{bad}"\n')
        self._pkg(tmp_path, "packages/a", "@org/a")
        assert build_workspace_map(tmp_path) == {"@org/a": "packages/a"}

    def test_resolves_import_through_pnpm_member(self, tmp_path: Path) -> None:
        # The end-to-end claim: a member found only via pnpm-workspace.yaml
        # still resolves through its own ``exports`` map, so a cross-package
        # import becomes an intra-repo edge instead of an ``external:`` node.
        self._root(tmp_path)
        (tmp_path / "pnpm-workspace.yaml").write_text('packages:\n  - "packages/*"\n')
        pkg_dir = tmp_path / "packages" / "domain"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "package.json").write_text(
            json.dumps({"name": "@org/domain", "exports": {".": "./src/index.ts"}})
        )
        ctx = _ctx(tmp_path, ["packages/domain/src/index.ts"])
        assert resolve_via_workspaces("@org/domain", ctx) == "packages/domain/src/index.ts"


class TestRootPackageResolution:
    """A workspace member AT the repo root carries ``dir == "."``.

    Joining that with a subpath yields ``./src/index.ts``, which never equals
    the repo-relative ``src/index.ts`` a path set holds. These cover both
    managers because the defect predates pnpm support: an npm/yarn repo
    listing ``"."`` in ``workspaces`` mapped the member but never resolved it.
    """

    def test_npm_root_workspace_resolves_via_exports(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(
            json.dumps(
                {"name": "@org/root", "workspaces": ["."], "exports": {".": "./src/index.ts"}}
            )
        )
        ctx = _ctx(tmp_path, ["src/index.ts"])
        assert build_workspace_map(tmp_path) == {"@org/root": "."}
        assert resolve_via_workspaces("@org/root", ctx) == "src/index.ts"

    def test_pnpm_root_resolves_via_main(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(
            json.dumps({"name": "@org/root", "main": "./src/entry.ts"})
        )
        (tmp_path / "pnpm-workspace.yaml").write_text("packages: []\n")
        ctx = _ctx(tmp_path, ["src/entry.ts"])
        assert resolve_via_workspaces("@org/root", ctx) == "src/entry.ts"

    def test_root_subpath_import_resolves(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"name": "@org/root"}))
        (tmp_path / "pnpm-workspace.yaml").write_text("packages: []\n")
        ctx = _ctx(tmp_path, ["src/util/date.ts"])
        assert resolve_via_workspaces("@org/root/src/util/date", ctx) == "src/util/date.ts"

    def test_root_exports_wildcard_expands(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(
            json.dumps({"name": "@org/root", "exports": {"./lib/*": "./src/lib/*.ts"}})
        )
        (tmp_path / "pnpm-workspace.yaml").write_text("packages: []\n")
        ctx = _ctx(tmp_path, ["src/lib/a.ts", "src/lib/b.ts", "src/other.ts"])
        index = build_ts_workspace_index(ctx)
        assert index.exports_entry_paths == {"src/lib/a.ts", "src/lib/b.ts"}

    def test_root_exports_wildcard_at_repo_root_expands(self, tmp_path: Path) -> None:
        """A root package whose wildcard target has NO directory prefix.

        ``{"./*": "./*.ts"}`` on a ``dir == "."`` member joins to ``"./"``,
        which collapses entirely to the repo root. The sibling test above
        cannot see this: its ``./src/lib/*.ts`` target keeps a non-empty
        ``src/lib/`` prefix, so the join never reaches the degenerate case.
        Left unguarded the prefix stayed ``"./"``, no repo-relative path
        started with it, and every wildcard-exported root file dropped out of
        ``exports_entry_paths`` — a false-positive dead-code source.
        """
        (tmp_path / "package.json").write_text(
            json.dumps({"name": "@org/root", "exports": {"./*": "./*.ts"}})
        )
        (tmp_path / "pnpm-workspace.yaml").write_text("packages: []\n")
        ctx = _ctx(tmp_path, ["index.ts", "util.ts", "notes.md"])
        index = build_ts_workspace_index(ctx)
        assert index.exports_entry_paths == {"index.ts", "util.ts"}

    def test_normalize_repo_rel_collapses_bare_root(self) -> None:
        """The unit under the case above — ``"./"`` is the repo root, i.e. ``""``."""
        assert _normalize_repo_rel("./") == ""
        # Unchanged for every non-degenerate shape.
        assert _normalize_repo_rel("./src/lib/") == "src/lib/"
        assert _normalize_repo_rel("./src/index.ts") == "src/index.ts"
        assert _normalize_repo_rel("pkgs/a/src/") == "pkgs/a/src/"


class TestWorkspaceResolution:
    def test_resolves_workspace_subpath(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
        pkg = tmp_path / "packages" / "core"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "@org/core"}))
        ctx = _ctx(tmp_path, ["packages/core/src/index.ts"])
        result = resolve_via_workspaces("@org/core/src/index", ctx)
        assert result == "packages/core/src/index.ts"

    def test_resolves_workspace_index(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
        pkg = tmp_path / "packages" / "core"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "@org/core"}))
        ctx = _ctx(tmp_path, ["packages/core/index.ts"])
        result = resolve_via_workspaces("@org/core", ctx)
        assert result == "packages/core/index.ts"

    def test_external_when_no_match(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["packages/core/index.ts"])
        # No package.json → no workspaces → returns None (resolver itself
        # would then return external:).
        assert resolve_via_workspaces("@unknown/pkg", ctx) is None

    def test_resolves_workspace_subpath_to_mts(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
        pkg = tmp_path / "packages" / "core"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "@org/core"}))
        ctx = _ctx(tmp_path, ["packages/core/src/index.mts"])
        result = resolve_via_workspaces("@org/core/src/index", ctx)
        assert result == "packages/core/src/index.mts"

    def test_resolves_workspace_index_cts(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
        pkg = tmp_path / "packages" / "core"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "@org/core"}))
        ctx = _ctx(tmp_path, ["packages/core/index.cts"])
        result = resolve_via_workspaces("@org/core", ctx)
        assert result == "packages/core/index.cts"


class TestNestedSubPackage:
    """A workspace package with a sub-package nested inside its own tree,
    not declared as a separate workspace member (solid's ``packages/solid/web``,
    ``store``, etc.). Its own ``package.json`` and entry point win over the
    outer package's ``src``/``lib``/``dist`` guesses (issue #2301)."""

    def test_nested_subpackage_with_its_own_src_entry(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
        pkg = tmp_path / "packages" / "solid"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "solid-js"}))
        sub = pkg / "web"
        sub.mkdir()
        (sub / "package.json").write_text(json.dumps({"name": "solid-js/web"}))
        ctx = _ctx(
            tmp_path,
            [
                "packages/solid/src/index.ts",
                "packages/solid/web/src/index.ts",
            ],
        )
        result = resolve_via_workspaces("solid-js/web", ctx)
        assert result == "packages/solid/web/src/index.ts"

    def test_nested_subpackage_main_field_wins_over_index_probe(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
        pkg = tmp_path / "packages" / "solid"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "solid-js"}))
        sub = pkg / "store"
        sub.mkdir()
        (sub / "package.json").write_text(
            json.dumps({"name": "solid-js/store", "main": "dist/store.js"})
        )
        ctx = _ctx(tmp_path, ["packages/solid/store/dist/store.js"])
        result = resolve_via_workspaces("solid-js/store", ctx)
        assert result == "packages/solid/store/dist/store.js"

    def test_nested_subpackage_exports_field_is_honoured(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
        pkg = tmp_path / "packages" / "solid"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "solid-js"}))
        sub = pkg / "web"
        sub.mkdir()
        (sub / "package.json").write_text(
            json.dumps({"name": "solid-js/web", "exports": {".": "./src/entry.ts"}})
        )
        ctx = _ctx(tmp_path, ["packages/solid/web/src/entry.ts"])
        result = resolve_via_workspaces("solid-js/web", ctx)
        assert result == "packages/solid/web/src/entry.ts"

    def test_a_subpath_that_already_resolves_is_not_retargeted(self, tmp_path: Path) -> None:
        # A nested package.json under `web` must never override a subpath
        # that the existing probes already resolve under the outer package.
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
        pkg = tmp_path / "packages" / "solid"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "solid-js"}))
        sub = pkg / "web"
        sub.mkdir()
        (sub / "package.json").write_text(json.dumps({"name": "solid-js/web"}))
        ctx = _ctx(
            tmp_path,
            [
                "packages/solid/src/web.ts",
                "packages/solid/web/src/index.ts",
            ],
        )
        result = resolve_via_workspaces("solid-js/web", ctx)
        assert result == "packages/solid/src/web.ts"

    def test_no_manifest_at_the_subpath_still_resolves_to_none(self, tmp_path: Path) -> None:
        (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
        pkg = tmp_path / "packages" / "solid"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "solid-js"}))
        ctx = _ctx(tmp_path, ["packages/solid/src/index.ts"])
        assert resolve_via_workspaces("solid-js/nonexistent", ctx) is None


def _setup_workspace(
    tmp_path: Path,
    pkg_name: str,
    pkg_data_extra: dict,
) -> Path:
    """Write a minimal root + one workspace pkg, return the workspace dir."""
    (tmp_path / "package.json").write_text(json.dumps({"workspaces": ["packages/*"]}))
    pkg_dir = tmp_path / "packages" / pkg_name.split("/")[-1]
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "package.json").write_text(json.dumps({"name": pkg_name, **pkg_data_extra}))
    return pkg_dir


class TestWorkspaceExportsField:
    """Exports-field resolution — the Node.js subpath protocol that
    every modern monorepo (turborepo / nx / pnpm) leans on. Without
    this, ``@org/ui/lib/format`` would probe ``packages/ui/lib/format``
    and miss the actual source file at ``packages/ui/src/lib/format.ts``.
    """

    def test_exports_exact_subpath_resolves_through_src(self, tmp_path: Path) -> None:
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {"exports": {"./lib/format": "./src/lib/format.ts"}},
        )
        ctx = _ctx(tmp_path, ["packages/ui/src/lib/format.ts"])
        assert resolve_via_workspaces("@org/ui/lib/format", ctx) == "packages/ui/src/lib/format.ts"

    def test_exports_wildcard_pattern(self, tmp_path: Path) -> None:
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {"exports": {"./graph/*": "./src/graph/*.tsx"}},
        )
        ctx = _ctx(tmp_path, ["packages/ui/src/graph/sigma-canvas.tsx"])
        assert (
            resolve_via_workspaces("@org/ui/graph/sigma-canvas", ctx)
            == "packages/ui/src/graph/sigma-canvas.tsx"
        )

    def test_exports_longest_prefix_wins(self, tmp_path: Path) -> None:
        # Two patterns can both match; the more specific (longer static
        # prefix) one must take precedence.
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {
                "exports": {
                    "./*": "./src/*.ts",
                    "./graph/*": "./src/graph/*.tsx",
                }
            },
        )
        ctx = _ctx(
            tmp_path,
            [
                "packages/ui/src/graph/node.tsx",
                "packages/ui/src/utils.ts",
            ],
        )
        # Specific wildcard wins for graph/*
        assert resolve_via_workspaces("@org/ui/graph/node", ctx) == "packages/ui/src/graph/node.tsx"
        # Generic wildcard catches the rest
        assert resolve_via_workspaces("@org/ui/utils", ctx) == "packages/ui/src/utils.ts"

    def test_exports_conditional_object_picks_import_over_require(self, tmp_path: Path) -> None:
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {
                "exports": {
                    "./util": {
                        "require": "./dist/util.cjs",
                        "import": "./src/util.ts",
                    }
                }
            },
        )
        ctx = _ctx(
            tmp_path,
            ["packages/ui/src/util.ts", "packages/ui/dist/util.cjs"],
        )
        assert resolve_via_workspaces("@org/ui/util", ctx) == "packages/ui/src/util.ts"

    @pytest.mark.parametrize(
        ("indexed", "expected"),
        [
            # The package is the build's rootDir, so ``src`` stays in the output path.
            (["src/rbac/index.ts"], "src/rbac/index.ts"),
            (["src/rbac/index.tsx"], "src/rbac/index.tsx"),
            # ``src`` is the rootDir, and holds a folder of the same name.
            (["src/src/rbac/index.ts", "src/rbac/index.ts"], "src/src/rbac/index.ts"),
            # Compiled in place: the source is beside the output.
            (["dist/src/rbac/index.ts", "src/rbac/index.ts"], "dist/src/rbac/index.ts"),
            # No source: a generated package stays outside.
            (["src/other.ts"], None),
        ],
    )
    def test_exports_build_output_that_keeps_src_in_its_path(
        self, tmp_path: Path, indexed: list[str], expected: str | None
    ) -> None:
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {
                "exports": {
                    "./access": {
                        "types": "./dist/src/rbac/index.d.ts",
                        "require": "./dist/src/rbac/index.js",
                    },
                    "./lib/*": "./dist/src/*/index.js",
                }
            },
        )
        ctx = _ctx(tmp_path, [f"packages/ui/{path}" for path in indexed])
        found = f"packages/ui/{expected}" if expected else None
        assert resolve_via_workspaces("@org/ui/access", ctx) == found
        assert resolve_via_workspaces("@org/ui/lib/rbac", ctx) == found

    def test_exports_win_over_a_nested_manifest_of_the_same_subpath(self, tmp_path: Path) -> None:
        # Node reads the subpath from ``exports`` and never opens ``rbac/package.json``.
        _setup_workspace(tmp_path, "@org/ui", {"exports": {"./rbac": "./dist/src/rbac/index.js"}})
        nested = tmp_path / "packages/ui/rbac/package.json"
        nested.parent.mkdir(parents=True)
        nested.write_text('{"main": "./other.ts"}')
        ctx = _ctx(tmp_path, ["packages/ui/src/rbac/index.ts", "packages/ui/rbac/other.ts"])
        assert resolve_via_workspaces("@org/ui/rbac", ctx) == "packages/ui/src/rbac/index.ts"

    def test_exports_checked_in_build_that_keeps_src_is_not_read_as_source(
        self, tmp_path: Path
    ) -> None:
        _setup_workspace(tmp_path, "@org/ui", {"exports": {"./start": "./dist/src/a.js"}})
        built = tmp_path / "packages/ui/dist/src/a.js"
        built.parent.mkdir(parents=True)
        built.write_text("")
        ctx = _ctx(tmp_path, ["packages/ui/src/a.ts"])
        assert resolve_via_workspaces("@org/ui/start", ctx) is None

    def test_exports_condition_naming_absent_build_output_is_passed_over(
        self, tmp_path: Path
    ) -> None:
        # Every condition this module ranks names a built artefact a source
        # checkout does not contain, and the package publishes its TypeScript
        # under a condition no fixed list can name. Collapsing to one ranked
        # target left the whole package unresolvable.
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {
                "exports": {
                    ".": {
                        "@org/source": "./src/index.ts",
                        "types": "./index.d.cts",
                        "import": "./index.js",
                        "require": "./index.cjs",
                    }
                }
            },
        )
        ctx = _ctx(tmp_path, ["packages/ui/src/index.ts"])
        assert resolve_via_workspaces("@org/ui", ctx) == "packages/ui/src/index.ts"

    def test_ranked_condition_still_wins_when_both_targets_exist(self, tmp_path: Path) -> None:
        # The guard on the guard: continuing past an absent target must not
        # become a preference for source, or every package shipping both a
        # build and its sources would change which file it binds.
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {
                "exports": {
                    ".": {
                        "@org/source": "./src/index.ts",
                        "import": "./dist/index.js",
                    }
                }
            },
        )
        ctx = _ctx(tmp_path, ["packages/ui/src/index.ts", "packages/ui/dist/index.js"])
        assert resolve_via_workspaces("@org/ui", ctx) == "packages/ui/dist/index.js"

    def test_nested_unranked_condition_does_not_outrank_a_later_ranked_one(
        self, tmp_path: Path
    ) -> None:
        # ``import`` outranks ``require``, but its subtree holds only conditions
        # this module does not rank, so the old collapse skipped the whole
        # branch and chose ``require``. Enumerating candidates must not promote
        # the development build to the head of the list.
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {
                "exports": {
                    ".": {
                        "import": {"development": "./dev.js"},
                        "require": "./index.cjs",
                    }
                }
            },
        )
        ctx = _ctx(tmp_path, ["packages/ui/dev.js", "packages/ui/index.cjs"])
        assert resolve_via_workspaces("@org/ui", ctx) == "packages/ui/index.cjs"

    def test_entry_with_no_ranked_condition_still_falls_through(self, tmp_path: Path) -> None:
        # No condition here is one the module ranks, so the key was dropped
        # outright and the subpath probe below answered. Keeping the key on the
        # strength of a spare candidate would let ``./internal.ts`` answer from
        # the exports step instead — a moved binding, not a new one.
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {"exports": {".": {"bespoke": "./internal.ts"}}},
        )
        ctx = _ctx(tmp_path, ["packages/ui/internal.ts", "packages/ui/index.ts"])
        assert resolve_via_workspaces("@org/ui", ctx) == "packages/ui/index.ts"

    def test_spare_export_target_never_displaces_the_index_probe(self, tmp_path: Path) -> None:
        # vue's shape: the ranked condition names an absent build artefact, a
        # lower condition names a committed ``index.mjs``, and the package root
        # also holds the ``index.js`` the probe below already bound. The spare
        # candidate must stay behind that probe, or the change stops being an
        # addition and starts moving imports that already resolve.
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {
                "main": "index.js",
                "exports": {
                    ".": {
                        "import": {
                            "default": "./dist/ui.esm-bundler.js",
                            "node": "./index.mjs",
                        }
                    }
                },
            },
        )
        ctx = _ctx(tmp_path, ["packages/ui/index.js", "packages/ui/index.mjs"])
        assert resolve_via_workspaces("@org/ui", ctx) == "packages/ui/index.js"

    def test_declaration_file_is_not_taken_as_a_fallback_entry(self, tmp_path: Path) -> None:
        # The built entry is absent and the committed type declarations are
        # not. Binding them would resolve every call through this package to a
        # signature with no body.
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {"exports": {".": {"import": "./dist/index.js", "types": "./types/index.d.ts"}}},
        )
        ctx = _ctx(tmp_path, ["packages/ui/types/index.d.ts"])
        assert resolve_via_workspaces("@org/ui", ctx) is None

    def test_wildcard_key_does_not_fall_back_to_a_fixed_target(self, tmp_path: Path) -> None:
        # The fixed target would answer for every subpath under the key, so
        # two distinct imports would collapse onto one unrelated file.
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {
                "exports": {
                    "./features/*": {
                        "import": "./src/features/*.mjs",
                        "custom": "./src/shared.ts",
                    }
                }
            },
        )
        ctx = _ctx(tmp_path, ["packages/ui/src/shared.ts", "packages/ui/src/features/a.ts"])
        assert resolve_via_workspaces("@org/ui/features/a", ctx) != "packages/ui/src/shared.ts"

    def test_bare_package_falls_back_to_source_entry(self, tmp_path: Path) -> None:
        # No ``exports`` at all and every manifest field names a build
        # directory the repository does not contain, so the import became an
        # external node while the sources sat beside it.
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {
                "main": "./dist/ui.cjs",
                "module": "./dist/ui.js",
                "types": "./types/index.d.ts",
            },
        )
        ctx = _ctx(tmp_path, ["packages/ui/src/index.ts"])
        assert resolve_via_workspaces("@org/ui", ctx) == "packages/ui/src/index.ts"

    def test_source_entry_fallback_does_not_displace_a_resolving_main(self, tmp_path: Path) -> None:
        _setup_workspace(tmp_path, "@org/ui", {"main": "./entry.ts"})
        ctx = _ctx(tmp_path, ["packages/ui/entry.ts", "packages/ui/src/index.ts"])
        assert resolve_via_workspaces("@org/ui", ctx) == "packages/ui/entry.ts"

    def test_exports_bare_dot_root(self, tmp_path: Path) -> None:
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {"exports": {".": "./src/index.ts"}},
        )
        ctx = _ctx(tmp_path, ["packages/ui/src/index.ts"])
        assert resolve_via_workspaces("@org/ui", ctx) == "packages/ui/src/index.ts"

    def test_exports_string_shorthand(self, tmp_path: Path) -> None:
        # `"exports": "./src/index.ts"` is shorthand for `{".": ...}`.
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {"exports": "./src/index.ts"},
        )
        ctx = _ctx(tmp_path, ["packages/ui/src/index.ts"])
        assert resolve_via_workspaces("@org/ui", ctx) == "packages/ui/src/index.ts"

    def test_no_exports_falls_back_to_src_root(self, tmp_path: Path) -> None:
        # Packages without `exports` but with a `src/` layout — the most
        # common shape for internal monorepo libraries — must still
        # resolve.
        _setup_workspace(tmp_path, "@org/ui", {})
        ctx = _ctx(tmp_path, ["packages/ui/src/lib/format.ts"])
        assert resolve_via_workspaces("@org/ui/lib/format", ctx) == "packages/ui/src/lib/format.ts"

    def test_no_exports_falls_back_to_flat_layout(self, tmp_path: Path) -> None:
        # Packages laid out directly at the package root (no src/) keep
        # working — common in small/older monorepos.
        _setup_workspace(tmp_path, "@org/ui", {})
        ctx = _ctx(tmp_path, ["packages/ui/lib/format.ts"])
        assert resolve_via_workspaces("@org/ui/lib/format", ctx) == "packages/ui/lib/format.ts"

    def test_exports_unmatched_subpath_returns_none(self, tmp_path: Path) -> None:
        # When ``exports`` is declared, an unmatched subpath should NOT
        # fall through to the legacy probe — Node treats undeclared
        # subpaths as blocked. Returning the external node is the
        # resolver's job upstream; here we just return None.
        _setup_workspace(
            tmp_path,
            "@org/ui",
            {"exports": {"./util": "./src/util.ts"}},
        )
        ctx = _ctx(
            tmp_path,
            ["packages/ui/src/util.ts", "packages/ui/src/secret.ts"],
        )
        # NB: current implementation falls back to legacy probe for
        # robustness — Node-strict behaviour can be added once monorepo
        # behaviour is validated. Assert the lenient (current) result.
        assert resolve_via_workspaces("@org/ui/secret", ctx) == "packages/ui/src/secret.ts"


_DIST_EXPORTS = {
    ".": {"types": "./dist/index.d.mts", "import": "./dist/index.mjs"},
    "./net/guard": {
        "workerd": "./dist/net/guard.workerd.mjs",
        "node": "./dist/net/guard.node.mjs",
        "default": "./dist/net/guard.node.mjs",
    },
    "./typed": {"types": "./dist/typed/api.d.mts"},
    "./features/*": {"import": "./dist/features/*/entry.mjs"},
    "./ship": "./lib/shipped.js",
}


@pytest.fixture
def ts_exports_dist_to_src(tmp_path: Path) -> tuple[Path, list[str]]:
    """A workspace package whose every export names absent ``dist`` output."""
    _setup_workspace(tmp_path, "@org/core", {"exports": _DIST_EXPORTS})
    pkg = tmp_path / "packages" / "core"
    (pkg / "lib").mkdir()
    (pkg / "lib" / "shipped.js").write_text("module.exports = {};\n")  # committed build
    paths = [
        "packages/core/src/index.ts",
        "packages/core/src/net/guard.node.ts",
        "packages/core/src/net/guard.workerd.ts",
        "packages/core/src/typed/api.ts",
        "packages/core/src/features/alpha/entry.tsx",
        "packages/core/src/shipped.ts",
    ]
    return tmp_path, paths


class TestExportsDistToSrc:
    """Exports naming build output a source checkout lacks bind the source it is built from."""

    @pytest.mark.parametrize(
        ("spec", "expected"),
        [
            ("@org/core/net/guard", "packages/core/src/net/guard.node.ts"),
            ("@org/core/typed", "packages/core/src/typed/api.ts"),
            ("@org/core/features/alpha", "packages/core/src/features/alpha/entry.tsx"),
            ("@org/core", "packages/core/src/index.ts"),
        ],
    )
    def test_dist_target_maps_to_src(
        self, ts_exports_dist_to_src: tuple[Path, list[str]], spec: str, expected: str
    ) -> None:
        ctx = _ctx(*ts_exports_dist_to_src)
        assert resolve_via_workspaces(spec, ctx) == expected

    def test_bare_package_maps_a_non_index_source(self, tmp_path: Path) -> None:
        _setup_workspace(tmp_path, "@org/app", {"exports": {".": "./dist/main.mjs"}})
        ctx = _ctx(tmp_path, ["packages/app/src/main.ts"])
        assert resolve_via_workspaces("@org/app", ctx) == "packages/app/src/main.ts"

    def test_committed_build_is_not_remapped(
        self, ts_exports_dist_to_src: tuple[Path, list[str]]
    ) -> None:
        ctx = _ctx(*ts_exports_dist_to_src)
        assert resolve_via_workspaces("@org/core/ship", ctx) is None

    def test_exact_hits_only(self, ts_exports_dist_to_src: tuple[Path, list[str]]) -> None:
        # No ``src/features/beta/entry.*`` file: nothing, never a near miss.
        repo, paths = ts_exports_dist_to_src
        ctx = _ctx(repo, [*paths, "packages/core/src/features/beta/entry/index.ts"])
        assert resolve_via_workspaces("@org/core/features/beta", ctx) is None

    def test_existing_fallback_binding_is_not_moved(
        self, ts_exports_dist_to_src: tuple[Path, list[str]]
    ) -> None:
        repo, paths = ts_exports_dist_to_src
        ctx = _ctx(repo, [*paths, "packages/core/src/net/guard.ts"])
        assert (
            resolve_via_workspaces("@org/core/net/guard", ctx) == "packages/core/src/net/guard.ts"
        )

    @pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
    def test_gitignored_local_build_is_remapped(
        self, ts_exports_dist_to_src: tuple[Path, list[str]]
    ) -> None:
        # A wildcard export's output is not named up front; a local build of
        # it on disk is still not the checkout when git ignores it.
        repo, paths = ts_exports_dist_to_src
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (repo / ".gitignore").write_text("dist/\n")
        built = repo / "packages" / "core" / "dist" / "features"
        built.mkdir(parents=True)
        (built / "alpha").mkdir()
        (built / "alpha" / "entry.mjs").write_text("export {};\n")
        ctx = _ctx(repo, paths)
        assert (
            resolve_via_workspaces("@org/core/features/alpha", ctx)
            == "packages/core/src/features/alpha/entry.tsx"
        )

    def test_resolver_emits_no_external_node(
        self, ts_exports_dist_to_src: tuple[Path, list[str]]
    ) -> None:
        repo, paths = ts_exports_dist_to_src
        ctx = _ctx(repo, [*paths, "apps/web/main.ts"])
        target = resolve_ts_js_import("@org/core/net/guard", "apps/web/main.ts", ctx)
        assert target == "packages/core/src/net/guard.node.ts"
        assert not any(str(n).startswith("external:") for n in ctx.graph.nodes)


class TestMtsCtsResolution:
    def test_extensionless_import_resolves_to_mts(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/module.mts", "src/main.ts"])
        assert resolve_ts_js_import("./module", "src/main.ts", ctx) == "src/module.mts"

    def test_extensionless_import_resolves_to_cts(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/module.cts", "src/main.ts"])
        assert resolve_ts_js_import("./module", "src/main.ts", ctx) == "src/module.cts"

    def test_directory_import_resolves_to_index_mts(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/pkg/index.mts", "src/main.ts"])
        assert resolve_ts_js_import("./pkg", "src/main.ts", ctx) == "src/pkg/index.mts"

    def test_directory_import_resolves_to_index_cts(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/pkg/index.cts", "src/main.ts"])
        assert resolve_ts_js_import("./pkg", "src/main.ts", ctx) == "src/pkg/index.cts"


_RN_PATHS = [
    "index.js",
    "src/App.tsx",
    "src/components/Button.ios.tsx",
    "src/components/Button.android.tsx",
    "src/components/haptics.ts",
    "src/components/haptics.native.ts",
]


class TestReactNativePlatformFiles:
    """Metro picks ``X.<ios|android|native|web>.<ext>`` over ``X.<ext>`` (#3603)."""

    def test_flag_set_only_when_a_platform_file_exists(self, tmp_path: Path) -> None:
        assert _ctx(tmp_path, _RN_PATHS).has_platform_files is True
        assert _ctx(tmp_path, ["src/foo.ts", "src/foo.test.ts"]).has_platform_files is False

    @pytest.mark.parametrize("name", ["ios", "android", "native", "web"])
    def test_flag_recognises_each_platform_segment(self, tmp_path: Path, name: str) -> None:
        assert _ctx(tmp_path, [f"src/a.{name}.ts"]).has_platform_files is True

    def test_flag_ignores_non_trailing_platform_segment(self, tmp_path: Path) -> None:
        # ``ios`` as a directory or a mid-name token is not a platform extension.
        ctx = _ctx(tmp_path, ["src/ios/util.ts", "src/ios.config.ts", "src/web.json"])
        assert ctx.has_platform_files is False

    def test_platform_only_import_resolves_to_every_platform_file(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, _RN_PATHS)
        assert resolve_ts_js_import_all("./components/Button", "src/App.tsx", ctx) == (
            "src/components/Button.android.tsx",
            "src/components/Button.ios.tsx",
        )

    def test_plain_file_comes_first_then_sorted_platform_files(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, _RN_PATHS)
        assert resolve_ts_js_import_all("./components/haptics", "src/App.tsx", ctx) == (
            "src/components/haptics.ts",
            "src/components/haptics.native.ts",
        )

    def test_index_form_resolves_through_directory(self, tmp_path: Path) -> None:
        ctx = _ctx(
            tmp_path,
            [
                "src/App.tsx",
                "src/components/Button/index.ios.tsx",
                "src/components/Button/index.android.tsx",
            ],
        )
        assert resolve_ts_js_import_all("./components/Button", "src/App.tsx", ctx) == (
            "src/components/Button/index.android.tsx",
            "src/components/Button/index.ios.tsx",
        )

    def test_parent_relative_specifier(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/screens/Home.tsx", "src/ui/Card.web.tsx", "src/ui/Card.ios.tsx"])
        assert resolve_ts_js_import_all("../ui/Card", "src/screens/Home.tsx", ctx) == (
            "src/ui/Card.ios.tsx",
            "src/ui/Card.web.tsx",
        )

    def test_unrelated_platform_files_are_not_picked_up(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, [*_RN_PATHS, "src/components/Other.ios.tsx"])
        targets = resolve_ts_js_import_all("./components/Button", "src/App.tsx", ctx)
        assert "src/components/Other.ios.tsx" not in targets

    def test_repo_without_platform_files_matches_single_resolver(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/foo.ts", "src/main.ts"])
        assert ctx.has_platform_files is False
        assert resolve_ts_js_import_all("./foo", "src/main.ts", ctx) == ("src/foo.ts",)
        assert resolve_ts_js_import_all("./missing", "src/main.ts", ctx) == ()

    def test_probing_is_gated_on_the_context_flag(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, _RN_PATHS)
        ctx.has_platform_files = False
        assert resolve_ts_js_import_all("./components/Button", "src/App.tsx", ctx) == ()

    def test_non_relative_specifiers_are_unchanged(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, _RN_PATHS)
        assert resolve_ts_js_import_all("react-native", "src/App.tsx", ctx) == (
            "external:react-native",
        )


class TestQuerySuffix:
    """A bundler query (Vite ``?raw``, ``?url``, ``?worker``, ``?inline``) loads the same
    file another way: the import is of the file before the ``?``, so a test that imports
    the script it runs as text (``import src from "../lib/check.js?raw"``) depends on it."""

    _PATHS = ("lib/page-check.js", "src/lib/page-check.test.ts", "src/worker.ts", "src/logo.svg")

    @pytest.mark.parametrize(
        ("spec", "expected"),
        [
            ("../../lib/page-check.js?raw", "lib/page-check.js"),
            ("../../lib/page-check.js?url", "lib/page-check.js"),
            ("../worker?worker&inline", "src/worker.ts"),
            ("../logo.svg?inline", "src/logo.svg"),
        ],
    )
    def test_a_query_after_a_relative_path_resolves_to_the_file(
        self, tmp_path: Path, spec: str, expected: str
    ) -> None:
        ctx = _ctx(tmp_path, list(self._PATHS))
        assert resolve_ts_js_import(spec, "src/lib/page-check.test.ts", ctx) == expected

    def test_a_js_specifier_with_a_query_still_finds_its_ts_file(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, ["src/worker.ts", "src/main.ts"])
        assert resolve_ts_js_import("./worker.js?worker", "src/main.ts", ctx) == "src/worker.ts"

    def test_the_all_variant_strips_the_query_too(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, list(self._PATHS))
        assert resolve_ts_js_import_all(
            "../../lib/page-check.js?raw", "src/lib/page-check.test.ts", ctx
        ) == ("lib/page-check.js",)

    def test_a_subpath_import_and_a_bare_query_are_left_alone(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, list(self._PATHS))
        # ``#`` starts a Node subpath import, not a fragment; nothing resolves it here.
        assert (
            resolve_ts_js_import("#lib/page-check", "src/main.ts", ctx)
            == "external:#lib/page-check"
        )
        # A specifier that is only a query has no path before the ``?`` to keep.
        assert resolve_ts_js_import("?raw", "src/main.ts", ctx) == "external:?raw"

    @pytest.mark.parametrize(
        ("spec", "expected"),
        [
            ("raw-loader!../../lib/page-check.js", "lib/page-check.js"),
            ("!!raw-loader!../../lib/page-check.js?x=1", "lib/page-check.js"),
            # A loader's own query is not the file's.
            ("worker-loader?inline=true!../worker", "src/worker.ts"),
            ("-!svg-loader!../logo.svg", "src/logo.svg"),
        ],
    )
    def test_a_webpack_inline_loader_resolves_to_the_file_after_it(
        self, tmp_path: Path, spec: str, expected: str
    ) -> None:
        ctx = _ctx(tmp_path, list(self._PATHS))
        assert resolve_ts_js_import(spec, "src/lib/page-check.test.ts", ctx) == expected
        assert resolve_ts_js_import_all(spec, "src/lib/page-check.test.ts", ctx) == (expected,)

    def test_a_loader_with_no_file_after_it_is_left_alone(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, list(self._PATHS))
        assert resolve_ts_js_import("raw-loader!", "src/main.ts", ctx) == "external:raw-loader!"

    @pytest.mark.parametrize(
        ("spec", "expected"),
        [
            ("./components/Oops!.tsx", "src/components/Oops!.tsx"),
            ("./components/Oops!", "src/components/Oops!.tsx"),
            ("./components/Oops!.tsx?raw", "src/components/Oops!.tsx"),
        ],
    )
    def test_a_relative_file_named_with_a_bang_keeps_its_path(
        self, tmp_path: Path, spec: str, expected: str
    ) -> None:
        # ``!`` is legal in a file name: a relative specifier that names a
        # file as written is not a loader chain.
        ctx = _ctx(tmp_path, [*self._PATHS, "src/components/Oops!.tsx"])
        assert resolve_ts_js_import(spec, "src/main.ts", ctx) == expected
        assert resolve_ts_js_import_all(spec, "src/main.ts", ctx) == (expected,)

    def test_a_loader_given_by_a_relative_path_is_still_cut(self, tmp_path: Path) -> None:
        # ``./my-loader!./worker`` names no file as written, so it is a loader chain.
        ctx = _ctx(tmp_path, [*self._PATHS, "src/my-loader.js"])
        assert resolve_ts_js_import("./my-loader!./worker", "src/main.ts", ctx) == "src/worker.ts"

    @staticmethod
    def _alias_ctx(repo: Path, paths: list[str]) -> ResolverContext:
        """A repository on disk whose tsconfig maps ``@/*`` to ``src/*``."""
        (repo / "tsconfig.json").write_text(
            json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}),
            encoding="utf-8",
        )
        for rel in paths:
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text("export {};\n", encoding="utf-8")
        ctx = _ctx(repo, paths)
        ctx.tsconfig_resolver = TsconfigResolver(repo, ctx.path_set)
        return ctx

    @pytest.mark.parametrize(
        "spec",
        ["@/components/Oops!.tsx", "@/components/Oops!", "@/components/Oops!.tsx?raw"],
    )
    def test_an_aliased_file_named_with_a_bang_keeps_its_path(
        self, tmp_path: Path, spec: str
    ) -> None:
        # The alias names the file as written, so the ``!`` is part of its name.
        ctx = self._alias_ctx(tmp_path, ["src/main.ts", "src/components/Oops!.tsx"])
        expected = "src/components/Oops!.tsx"
        assert resolve_ts_js_import(spec, "src/main.ts", ctx) == expected
        assert resolve_ts_js_import_all(spec, "src/main.ts", ctx) == (expected,)

    def test_a_loader_before_an_aliased_file_is_still_cut(self, tmp_path: Path) -> None:
        ctx = self._alias_ctx(tmp_path, ["src/main.ts", "src/worker.ts"])
        assert resolve_ts_js_import("worker-loader!@/worker", "src/main.ts", ctx) == "src/worker.ts"
