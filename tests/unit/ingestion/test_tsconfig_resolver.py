"""Tests for TsconfigResolver — path alias resolution for TS/JS imports."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.ingestion.tsconfig_resolver import TsconfigResolver

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _make_resolver(
    tmp_path: Path,
    configs: dict[str, dict],
    path_set: set[str],
) -> TsconfigResolver:
    """Write tsconfig JSON files and return a resolver for the tmp dir."""
    for rel_path, data in configs.items():
        _write_json(tmp_path / rel_path, data)
    return TsconfigResolver(repo_path=tmp_path, path_set=path_set)


def _importer(tmp_path: Path, rel: str) -> str:
    """Return absolute path string for a repo-relative importer."""
    return str(tmp_path / rel)


# ---------------------------------------------------------------------------
# Next.js @/* alias
# ---------------------------------------------------------------------------


class TestBasicAliasResolution:
    def test_nextjs_at_alias(self, tmp_path: Path) -> None:
        """@/* maps to src/* — Next.js default."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./src/*"]},
                    }
                }
            },
            path_set={"src/components/Button.tsx", "src/utils/format.ts"},
        )
        result = resolver.resolve("@/components/Button", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/components/Button.tsx"

        result = resolver.resolve("@/utils/format", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/utils/format.ts"

    def test_baseurl_without_paths(self, tmp_path: Path) -> None:
        """baseUrl: 'src' resolves bare imports like 'utils/format'."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {"baseUrl": "src"},
                }
            },
            path_set={"src/utils/format.ts", "src/services/api.ts"},
        )
        result = resolver.resolve("utils/format", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/utils/format.ts"

        result = resolver.resolve("services/api", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/services/api.ts"

    def test_multi_dot_specifier_resolves_to_tsx(self, tmp_path: Path) -> None:
        """``@/app/layout.config`` must resolve to ``app/layout.config.tsx``
        — not ``app/layout.tsx``. The earlier ``Path.with_suffix`` probe
        would clobber the ``.config`` segment.
        """
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./*"]},
                    }
                }
            },
            path_set={"app/layout.tsx", "app/layout.config.tsx"},
        )
        result = resolver.resolve("@/app/layout.config", _importer(tmp_path, "app/page.tsx"))
        assert result == "app/layout.config.tsx"

    def test_exact_non_wildcard_mapping(self, tmp_path: Path) -> None:
        """paths: {'utils': ['./src/utils/index.ts']} — exact key, no wildcard."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"utils": ["./src/utils/index.ts"]},
                    }
                }
            },
            path_set={"src/utils/index.ts"},
        )
        result = resolver.resolve("utils", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/utils/index.ts"


# ---------------------------------------------------------------------------
# Directory index resolution
# ---------------------------------------------------------------------------


class TestIndexResolution:
    def test_alias_resolves_to_directory_index(self, tmp_path: Path) -> None:
        """@/Button resolves to src/Button/index.ts when src/Button.ts doesn't exist."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./src/*"]},
                    }
                }
            },
            path_set={"src/Button/index.ts"},
        )
        result = resolver.resolve("@/Button", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/Button/index.ts"

    def test_alias_resolves_to_directory_index_tsx(self, tmp_path: Path) -> None:
        """Tries index.tsx when index.ts isn't in path_set."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./src/*"]},
                    }
                }
            },
            path_set={"src/Button/index.tsx"},
        )
        result = resolver.resolve("@/Button", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/Button/index.tsx"


# ---------------------------------------------------------------------------
# Pattern specificity
# ---------------------------------------------------------------------------


class TestPatternSpecificity:
    def test_specific_pattern_wins_over_broad(self, tmp_path: Path) -> None:
        """@components/* is tried before @/* for '@components/Button'."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {
                            "@/*": ["./src/*"],
                            "@components/*": ["./src/ui/components/*"],
                        },
                    }
                }
            },
            path_set={
                "src/ui/components/Button.tsx",
                "src/components/Button.tsx",
            },
        )
        result = resolver.resolve("@components/Button", _importer(tmp_path, "src/app.tsx"))
        # Should match @components/* (more specific) -> src/ui/components/*
        assert result == "src/ui/components/Button.tsx"


# ---------------------------------------------------------------------------
# Multiple candidates
# ---------------------------------------------------------------------------


class TestMultipleCandidates:
    def test_first_matching_candidate_wins(self, tmp_path: Path) -> None:
        """['./src/*', './lib/*'] — first candidate that resolves wins."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./src/*", "./lib/*"]},
                    }
                }
            },
            path_set={"src/utils.ts", "lib/utils.ts"},
        )
        result = resolver.resolve("@/utils", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/utils.ts"  # src/* tried first

    def test_second_candidate_when_first_missing(self, tmp_path: Path) -> None:
        """Falls to second candidate when first doesn't exist in path_set."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./src/*", "./lib/*"]},
                    }
                }
            },
            path_set={"lib/utils.ts"},
        )
        result = resolver.resolve("@/utils", _importer(tmp_path, "src/app.tsx"))
        assert result == "lib/utils.ts"


# ---------------------------------------------------------------------------
# jsconfig.json support
# ---------------------------------------------------------------------------


class TestJsconfig:
    def test_jsconfig_fallback(self, tmp_path: Path) -> None:
        """jsconfig.json used when no tsconfig.json present."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "jsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./src/*"]},
                    }
                }
            },
            path_set={"src/utils.js"},
        )
        result = resolver.resolve("@/utils", _importer(tmp_path, "src/app.js"))
        assert result == "src/utils.js"

    def test_tsconfig_wins_over_jsconfig(self, tmp_path: Path) -> None:
        """Both in same dir -> tsconfig takes precedence."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./src/*"]},
                    }
                },
                "jsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./other/*"]},
                    }
                },
            },
            path_set={"src/utils.ts", "other/utils.ts"},
        )
        result = resolver.resolve("@/utils", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/utils.ts"  # tsconfig's mapping, not jsconfig's


# ---------------------------------------------------------------------------
# Extends chains
# ---------------------------------------------------------------------------


class TestExtendsChain:
    def test_child_paths_override_parent(self, tmp_path: Path) -> None:
        """Child has own paths -> parent paths ignored entirely."""
        _write_json(
            tmp_path / "tsconfig.base.json",
            {
                "compilerOptions": {
                    "baseUrl": ".",
                    "paths": {"@/*": ["./parent-src/*"]},
                }
            },
        )
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "extends": "./tsconfig.base.json",
                    "compilerOptions": {
                        "paths": {"@/*": ["./src/*"]},
                    },
                }
            },
            path_set={"src/utils.ts", "parent-src/utils.ts"},
        )
        result = resolver.resolve("@/utils", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/utils.ts"

    def test_child_inherits_parent_paths(self, tmp_path: Path) -> None:
        """Child has no paths -> parent's paths are used."""
        _write_json(
            tmp_path / "tsconfig.base.json",
            {
                "compilerOptions": {
                    "baseUrl": ".",
                    "paths": {"@/*": ["./src/*"]},
                }
            },
        )
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "extends": "./tsconfig.base.json",
                    "compilerOptions": {"strict": True},
                }
            },
            path_set={"src/utils.ts"},
        )
        result = resolver.resolve("@/utils", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/utils.ts"

    def test_extends_chain_two_levels(self, tmp_path: Path) -> None:
        """Grandparent baseUrl inherited through two-level chain."""
        _write_json(
            tmp_path / "tsconfig.grandparent.json",
            {"compilerOptions": {"baseUrl": "src"}},
        )
        _write_json(
            tmp_path / "tsconfig.parent.json",
            {
                "extends": "./tsconfig.grandparent.json",
                "compilerOptions": {
                    "paths": {"@/*": ["./*"]},
                },
            },
        )
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "extends": "./tsconfig.parent.json",
                    "compilerOptions": {"strict": True},
                }
            },
            path_set={"src/utils.ts"},
        )
        # Inherits paths from parent and baseUrl from grandparent.
        # paths @/* -> [./*] resolved against baseUrl "src" -> src/*
        result = resolver.resolve("@/utils", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/utils.ts"

    def test_extends_from_node_modules(self, tmp_path: Path) -> None:
        """extends: '@tsconfig/next' resolved from node_modules.

        The parent config in node_modules sets strict options; the child
        project config adds its own baseUrl + paths relative to the project.
        """
        nm_pkg = tmp_path / "node_modules" / "@tsconfig" / "next"
        nm_pkg.mkdir(parents=True)
        _write_json(
            nm_pkg / "tsconfig.json",
            {
                "compilerOptions": {
                    "strict": True,
                    "esModuleInterop": True,
                }
            },
        )
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "extends": "@tsconfig/next",
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./src/*"]},
                    },
                }
            },
            path_set={"src/utils.ts"},
        )
        result = resolver.resolve("@/utils", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/utils.ts"

    def test_circular_extends(self, tmp_path: Path) -> None:
        """Circular extends chain logs warning, no crash, returns None."""
        _write_json(
            tmp_path / "a.json",
            {"extends": "./b.json", "compilerOptions": {}},
        )
        _write_json(
            tmp_path / "b.json",
            {"extends": "./a.json", "compilerOptions": {}},
        )
        # Should not hang or crash.
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "extends": "./a.json",
                    "compilerOptions": {
                        "paths": {"@/*": ["./src/*"]},
                    },
                }
            },
            path_set={"src/utils.ts"},
        )
        # Still resolves because tsconfig.json itself has paths.
        result = resolver.resolve("@/utils", _importer(tmp_path, "src/app.tsx"))
        assert result == "src/utils.ts"


# ---------------------------------------------------------------------------
# Monorepo
# ---------------------------------------------------------------------------


class TestMonorepo:
    def test_per_package_tsconfig(self, tmp_path: Path) -> None:
        """Files in packages/web use web's tsconfig; packages/api use api's."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "packages/web/tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./src/*"]},
                    }
                },
                "packages/api/tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./lib/*"]},
                    }
                },
            },
            path_set={
                "packages/web/src/Button.tsx",
                "packages/api/lib/handler.ts",
            },
        )
        # Web file resolves via web tsconfig.
        result = resolver.resolve("@/Button", _importer(tmp_path, "packages/web/src/app.tsx"))
        assert result == "packages/web/src/Button.tsx"

        # API file resolves via api tsconfig.
        result = resolver.resolve("@/handler", _importer(tmp_path, "packages/api/lib/index.ts"))
        assert result == "packages/api/lib/handler.ts"


# ---------------------------------------------------------------------------
# Fallback / backwards compat
# ---------------------------------------------------------------------------


class TestFallback:
    def test_no_tsconfig_at_all(self, tmp_path: Path) -> None:
        """Empty repo -> resolve() always returns None."""
        resolver = TsconfigResolver(repo_path=tmp_path, path_set={"src/utils.ts"})
        result = resolver.resolve("@/utils", _importer(tmp_path, "src/app.tsx"))
        assert result is None

    def test_no_match_returns_none(self, tmp_path: Path) -> None:
        """Unmatched alias -> None (caller creates external: node)."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./src/*"]},
                    }
                }
            },
            path_set={"src/utils.ts"},
        )
        # "react" doesn't match any alias pattern and baseUrl won't find it.
        result = resolver.resolve("react", _importer(tmp_path, "src/app.tsx"))
        assert result is None

    def test_alias_candidate_missing_returns_none(self, tmp_path: Path) -> None:
        """Alias matches but resolved file not in path_set -> None."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {
                        "baseUrl": ".",
                        "paths": {"@/*": ["./src/*"]},
                    }
                }
            },
            path_set=set(),  # empty path_set
        )
        result = resolver.resolve("@/nonexistent", _importer(tmp_path, "src/app.tsx"))
        assert result is None


# ---------------------------------------------------------------------------
# _match_alias unit tests
# ---------------------------------------------------------------------------


class TestMatchAlias:
    def test_exact_match(self) -> None:
        assert TsconfigResolver._match_alias("utils", "utils") == ""

    def test_exact_no_match(self) -> None:
        assert TsconfigResolver._match_alias("utils", "lodash") is None

    def test_wildcard_match(self) -> None:
        assert TsconfigResolver._match_alias("@/*", "@/components/Button") == "components/Button"

    def test_wildcard_no_match(self) -> None:
        assert TsconfigResolver._match_alias("@components/*", "@/Button") is None

    def test_wildcard_with_suffix(self) -> None:
        assert TsconfigResolver._match_alias("@/*.js", "@/utils.js") == "utils"

    def test_wildcard_empty_capture(self) -> None:
        assert TsconfigResolver._match_alias("@/*", "@/") == ""


class TestMtsCtsAliasResolution:
    def _resolver(self, tmp_path: Path, path_set: set[str]) -> TsconfigResolver:
        return _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./src/*"]}}
                }
            },
            path_set=path_set,
        )

    def test_alias_resolves_to_mts(self, tmp_path: Path) -> None:
        resolver = self._resolver(tmp_path, {"src/module.mts"})
        result = resolver.resolve("@/module", _importer(tmp_path, "src/app.ts"))
        assert result == "src/module.mts"

    def test_alias_resolves_to_cts(self, tmp_path: Path) -> None:
        resolver = self._resolver(tmp_path, {"src/module.cts"})
        result = resolver.resolve("@/module", _importer(tmp_path, "src/app.ts"))
        assert result == "src/module.cts"

    def test_alias_directory_resolves_to_index_mts(self, tmp_path: Path) -> None:
        resolver = self._resolver(tmp_path, {"src/pkg/index.mts"})
        result = resolver.resolve("@/pkg", _importer(tmp_path, "src/app.ts"))
        assert result == "src/pkg/index.mts"


class TestAliasWithEmittedExtension:
    """An alias written with the emitted extension names the source: ``@/x.js`` is ``x.ts``."""

    @pytest.mark.parametrize(
        ("files", "specifier", "expected"),
        [
            ({"src/store.ts"}, "@/store.js", "src/store.ts"),
            ({"src/panel.tsx"}, "@/panel.js", "src/panel.tsx"),
            ({"src/module.mts"}, "@/module.mjs", "src/module.mts"),
            ({"src/both.js", "src/both.ts"}, "@/both.js", "src/both.js"),
            ({"src/util.tsx"}, "@/util.mjs", None),
            ({"src/util.mts"}, "@/util.js", None),
            ({"src/panel.ts"}, "@/panel.jsx", "src/panel.ts"),
            ({"src/icons/close.tsx"}, "@/icons/close.svg", None),
        ],
        ids=[
            "js-to-ts",
            "js-to-tsx",
            "mjs-to-mts",
            "written-js-wins",
            "mjs-not-tsx",
            "js-not-mts",
            "jsx-to-ts",
            "svg-not-tsx",
        ],
    )
    def test_resolves_source_of_emitted_extension(
        self, tmp_path: Path, files: set[str], specifier: str, expected: str | None
    ) -> None:
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./src/*"]}}
                }
            },
            path_set=files,
        )
        assert resolver.resolve(specifier, _importer(tmp_path, "src/app.ts")) == expected

    def test_package_name_with_dot_is_no_source_file(self, tmp_path: Path) -> None:
        resolver = _make_resolver(
            tmp_path,
            configs={"tsconfig.json": {"compilerOptions": {"baseUrl": "src"}}},
            path_set={"src/socket.ts"},
        )
        assert resolver.resolve("socket.io-client", _importer(tmp_path, "src/app.ts")) is None


# ---------------------------------------------------------------------------
# Commented tsconfig.json (JSONC) support
# ---------------------------------------------------------------------------


class TestCommentedTsconfig:
    def test_single_line_and_block_comments_in_tsconfig(self, tmp_path: Path) -> None:
        """TypeScript allows // and /* */ comments in tsconfig.json."""
        config_content = """\
        {
          // Top-level comment
          "compilerOptions": {
            "baseUrl": ".",
            /* Multi-line
               block comment */
            "paths": {
              // aliases for app code
              "@/*": ["./src/*"],
            },
          },
        }
        """
        tsconfig = tmp_path / "tsconfig.json"
        tsconfig.write_text(config_content, encoding="utf-8")

        resolver = TsconfigResolver(
            repo_path=tmp_path,
            path_set={"src/components/ui/button.tsx", "src/app/page.tsx"},
        )
        result = resolver.resolve("@/components/ui/button", _importer(tmp_path, "src/app/page.tsx"))
        assert result == "src/components/ui/button.tsx"

    def test_wildcards_and_string_literals_with_slashes_preserved(self, tmp_path: Path) -> None:
        """String literals with /* or // (like @/* or http://) must not be corrupted."""
        config_content = """\
        {
          "$schema": "https://json.schemastore.org/tsconfig",
          "compilerOptions": {
            "baseUrl": ".",
            "paths": {
              "@/*": ["./src/*"],
              "lib/*": ["./packages/*"], // inline comment
            }
          }
        }
        """
        tsconfig = tmp_path / "tsconfig.json"
        tsconfig.write_text(config_content, encoding="utf-8")

        data = TsconfigResolver._parse_json_lenient(tsconfig)
        assert data is not None
        assert data["$schema"] == "https://json.schemastore.org/tsconfig"
        assert data["compilerOptions"]["paths"] == {
            "@/*": ["./src/*"],
            "lib/*": ["./packages/*"],
        }

    def test_config_saved_with_a_bom_keeps_its_aliases(self, tmp_path: Path) -> None:
        config = {"compilerOptions": {"baseUrl": ".", "paths": {"@app/*": ["./client/*"]}}}
        (tmp_path / "tsconfig.json").write_text(json.dumps(config), encoding="utf-8-sig")

        resolver = TsconfigResolver(
            repo_path=tmp_path, path_set={"client/api.ts", "client/main.ts"}
        )
        result = resolver.resolve("@app/api", _importer(tmp_path, "client/main.ts"))
        assert result == "client/api.ts"


# ---------------------------------------------------------------------------
# Solution-style configs ("files": [] plus "references")
# ---------------------------------------------------------------------------


class TestProjectReferences:
    def test_vite_solution_config_uses_the_app_project(self, tmp_path: Path) -> None:
        """The layout ``npm create vite`` scaffolds: the aliases live in tsconfig.app.json."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "files": [],
                    "references": [
                        {"path": "./tsconfig.app.json"},
                        {"path": "./tsconfig.node.json"},
                    ],
                },
                "tsconfig.app.json": {
                    "compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./src/*"]}},
                    "include": ["src"],
                },
                "tsconfig.node.json": {"include": ["vite.config.ts"]},
            },
            path_set={"src/App.tsx", "src/components/button.tsx", "vite.config.ts"},
        )
        assert (
            resolver.resolve("@/components/button", _importer(tmp_path, "src/App.tsx"))
            == "src/components/button.tsx"
        )
        # vite.config.ts belongs to tsconfig.node.json, which has no aliases.
        assert (
            resolver.resolve("@/components/button", _importer(tmp_path, "vite.config.ts")) is None
        )

    def test_each_file_takes_the_aliases_of_its_own_project(self, tmp_path: Path) -> None:
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "files": [],
                    "references": [
                        {"path": "./tsconfig.web.json"},
                        {"path": "./tsconfig.server.json"},
                    ],
                },
                "tsconfig.web.json": {
                    "compilerOptions": {"paths": {"@/*": ["./web/src/*"]}},
                    "include": ["web/**/*.ts"],
                },
                "tsconfig.server.json": {
                    "compilerOptions": {"paths": {"@/*": ["./server/src/*"]}},
                    "include": ["server/**/*.ts"],
                },
            },
            path_set={"web/src/db.ts", "server/src/db.ts", "web/main.ts", "server/main.ts"},
        )
        assert resolver.resolve("@/db", _importer(tmp_path, "web/main.ts")) == "web/src/db.ts"
        assert resolver.resolve("@/db", _importer(tmp_path, "server/main.ts")) == "server/src/db.ts"

    def test_referenced_project_inherits_include_through_extends(self, tmp_path: Path) -> None:
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {"files": [], "references": [{"path": "./tsconfig.app.json"}]},
                "tsconfig.base.json": {"include": ["src"]},
                "tsconfig.app.json": {
                    "extends": "./tsconfig.base.json",
                    "compilerOptions": {"paths": {"~/*": ["./src/*"]}},
                },
            },
            path_set={"src/main.ts", "src/lib/util.ts"},
        )
        assert (
            resolver.resolve("~/lib/util", _importer(tmp_path, "src/main.ts")) == "src/lib/util.ts"
        )

    def test_excluded_file_falls_to_the_next_project(self, tmp_path: Path) -> None:
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "files": [],
                    "references": [
                        {"path": "./tsconfig.app.json"},
                        {"path": "./tsconfig.legacy.json"},
                    ],
                },
                "tsconfig.app.json": {
                    "compilerOptions": {"paths": {"#/*": ["./src/*"]}},
                    "include": ["src"],
                    "exclude": ["src/legacy"],
                },
                "tsconfig.legacy.json": {
                    "compilerOptions": {"paths": {"#/*": ["./src/legacy/*"]}},
                    "files": ["src/legacy/old.ts"],
                },
            },
            path_set={"src/util.ts", "src/legacy/util.ts", "src/legacy/old.ts", "src/new.ts"},
        )
        assert resolver.resolve("#/util", _importer(tmp_path, "src/new.ts")) == "src/util.ts"
        assert (
            resolver.resolve("#/util", _importer(tmp_path, "src/legacy/old.ts"))
            == "src/legacy/util.ts"
        )

    def test_reference_to_a_directory_and_a_nested_solution(self, tmp_path: Path) -> None:
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {"files": [], "references": [{"path": "./config"}]},
                "config/tsconfig.json": {
                    "files": [],
                    "references": [{"path": "./tsconfig.app.json"}],
                },
                "config/tsconfig.app.json": {
                    "compilerOptions": {"paths": {"@/*": ["../src/*"]}},
                    "include": ["../src"],
                },
            },
            path_set={"src/main.ts", "src/util.ts"},
        )
        assert resolver.resolve("@/util", _importer(tmp_path, "src/main.ts")) == "src/util.ts"

    def test_file_no_project_owns_keeps_the_solution_config(self, tmp_path: Path) -> None:
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "compilerOptions": {"baseUrl": "."},
                    "files": [],
                    "references": [{"path": "./tsconfig.app.json"}],
                },
                "tsconfig.app.json": {"include": ["src"]},
            },
            path_set={"scripts/build.ts", "lib/util.ts"},
        )
        assert (
            resolver.resolve("lib/util", _importer(tmp_path, "scripts/build.ts")) == "lib/util.ts"
        )

    def test_shared_project_references_memoize_reads_and_preserve_precedence(
        self, tmp_path: Path
    ) -> None:
        """Diamond DAG project references must stay linear in distinct configs."""

        class _CountingResolver(TsconfigResolver):
            def __init__(self, repo_path: Path, path_set: set[str]) -> None:
                self.reads = 0
                super().__init__(repo_path=repo_path, path_set=path_set)

            def _read_config(self, config_path: Path) -> dict | None:
                self.reads += 1
                return super()._read_config(config_path)

        configs: dict[str, dict] = {
            "tsconfig.json": {
                "files": [],
                "references": [{"path": "./a0.json"}, {"path": "./b0.json"}],
            }
        }
        levels = 8
        for i in range(levels):
            targets = [f"a{i + 1}", f"b{i + 1}"] if i + 1 < levels else ["first", "second"]
            refs = [{"path": f"./{t}.json"} for t in targets]
            configs[f"a{i}.json"] = {"files": [], "references": refs}
            configs[f"b{i}.json"] = {"files": [], "references": refs}
        for name in ("first", "second"):
            configs[f"{name}.json"] = {
                "files": ["src/main.ts"],
                "compilerOptions": {"baseUrl": ".", "paths": {"@target": [f"src/{name}"]}},
            }

        for rel_path, data in configs.items():
            _write_json(tmp_path / rel_path, data)

        resolver = _CountingResolver(
            repo_path=tmp_path,
            path_set={"src/main.ts", "src/first.ts", "src/second.ts"},
        )
        owners = resolver._config_projects[(tmp_path / "tsconfig.json").resolve()]
        assert len(owners) == 2
        assert resolver.resolve("@target", _importer(tmp_path, "src/main.ts")) == "src/first.ts"
        # 19 distinct configs -> linear reads instead of 2^8 exponential expansion.
        assert resolver.reads <= len(configs) * 3

    def test_cyclic_project_references_preserve_cycle_handling(self, tmp_path: Path) -> None:
        """Mutual project references must terminate and keep resolving distinct owners."""
        resolver = _make_resolver(
            tmp_path,
            configs={
                "tsconfig.json": {
                    "files": [],
                    "references": [{"path": "./pkg_a.json"}, {"path": "./pkg_b.json"}],
                },
                "pkg_a.json": {
                    "files": ["a/index.ts"],
                    "compilerOptions": {"paths": {"@alias": ["./a/target.ts"]}},
                    "references": [{"path": "./pkg_b.json"}],
                },
                "pkg_b.json": {
                    "files": ["b/index.ts"],
                    "compilerOptions": {"paths": {"@alias": ["./b/target.ts"]}},
                    "references": [{"path": "./pkg_a.json"}],
                },
            },
            path_set={"a/index.ts", "a/target.ts", "b/index.ts", "b/target.ts"},
        )
        assert resolver.resolve("@alias", _importer(tmp_path, "a/index.ts")) == "a/target.ts"
        assert resolver.resolve("@alias", _importer(tmp_path, "b/index.ts")) == "b/target.ts"
