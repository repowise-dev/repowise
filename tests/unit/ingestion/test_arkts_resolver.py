"""Unit tests for ArkTS import resolution and oh-package.json5 parsing."""

from __future__ import annotations

from pathlib import Path

import networkx as nx

from repowise.core.ingestion.resolvers import ResolverContext, resolve_import
from repowise.core.ingestion.resolvers.arkts import parse_json5


class TestJson5Parser:
    def test_parses_comments_trailing_commas_and_single_quotes(self) -> None:
        raw = """\
        {
          // HarmonyOS module manifest
          name: 'entry',
          /* dependencies block */
          "dependencies": {
            "libspektralab.so": "file:./src/main/cpp/types/libspektralab",
          },
        }
        """
        data = parse_json5(raw, "module.json5")
        assert data is not None
        assert data["name"] == "entry"
        assert data["dependencies"]["libspektralab.so"] == "file:./src/main/cpp/types/libspektralab"

    def test_string_values_keep_commas_colons_and_brackets(self) -> None:
        raw = """\
        {
          // a comment makes this JSON5, not JSON
          "label": "Hello, world: demo",
          tags: ['a, b: c', "x,]"],
        }
        """
        data = parse_json5(raw, "module.json5")
        assert data == {"label": "Hello, world: demo", "tags": ["a, b: c", "x,]"]}


class TestArkTsResolver:
    def test_resolves_relative_ets_and_index_files(self, tmp_path: Path) -> None:
        paths = {
            "entry/src/main/ets/pages/Index.ets",
            "entry/src/main/ets/pages/BatchContactSheet.ets",
            "entry/src/main/ets/common/BatchRules.ets",
            "entry/src/main/ets/widgets/Index.ets",
        }
        ctx = ResolverContext(path_set=paths, stem_map={}, graph=nx.DiGraph(), repo_path=tmp_path)

        assert (
            resolve_import("./BatchContactSheet", "entry/src/main/ets/pages/Index.ets", "arkts", ctx)
            == "entry/src/main/ets/pages/BatchContactSheet.ets"
        )
        assert (
            resolve_import("../common/BatchRules", "entry/src/main/ets/pages/Index.ets", "arkts", ctx)
            == "entry/src/main/ets/common/BatchRules.ets"
        )
        assert (
            resolve_import("../widgets", "entry/src/main/ets/pages/Index.ets", "arkts", ctx)
            == "entry/src/main/ets/widgets/Index.ets"
        )

    def test_resolves_oh_package_local_file_dependencies_and_subpaths(self, tmp_path: Path) -> None:
        (tmp_path / "entry").mkdir(parents=True)
        (tmp_path / "entry" / "oh-package.json5").write_text(
            '{\n  "name": "entry",\n  "dependencies": {\n'
            '    "libspektralab.so": "file:./src/main/cpp/types/libspektralab",\n'
            '    "@local/shared": "file:../shared",\n'
            "  }\n}\n",
            encoding="utf-8",
        )
        napi_dir = tmp_path / "entry/src/main/cpp/types/libspektralab"
        napi_dir.mkdir(parents=True)
        (napi_dir / "oh-package.json5").write_text(
            '{"name": "libspektralab.so", "types": "./index.d.ts"}',
            encoding="utf-8",
        )
        shared_dir = tmp_path / "shared"
        shared_dir.mkdir(parents=True)
        (shared_dir / "oh-package.json5").write_text(
            '{"name": "@local/shared", "main": "./Index.ets"}',
            encoding="utf-8",
        )

        paths = {
            "entry/src/main/ets/pages/Index.ets",
            "entry/src/main/cpp/types/libspektralab/index.d.ts",
            "shared/Index.ets",
            "shared/src/main/ets/Utils.ets",
        }
        ctx = ResolverContext(path_set=paths, stem_map={}, graph=nx.DiGraph(), repo_path=tmp_path)

        assert (
            resolve_import("libspektralab.so", "entry/src/main/ets/pages/Index.ets", "arkts", ctx)
            == "entry/src/main/cpp/types/libspektralab/index.d.ts"
        )
        assert (
            resolve_import("@local/shared", "entry/src/main/ets/pages/Index.ets", "arkts", ctx)
            == "shared/Index.ets"
        )
        assert (
            resolve_import(
                "@local/shared/src/main/ets/Utils",
                "entry/src/main/ets/pages/Index.ets",
                "arkts",
                ctx,
            )
            == "shared/src/main/ets/Utils.ets"
        )
        assert (
            resolve_import("@kit.ImageKit", "entry/src/main/ets/pages/Index.ets", "arkts", ctx)
            == "external:@kit.ImageKit"
        )
