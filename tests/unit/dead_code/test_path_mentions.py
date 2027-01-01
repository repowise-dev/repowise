"""An unreachable file another file names by path is not deletion-ready.

A build script that reads a file by path, or a JSON manifest that lists it,
uses the file without an import edge. Such a finding is in doubt, and it is
dropped when a CI workflow, build file, manifest or shell script names it. A
bare stem is no path, and a file nobody names keeps its confidence.
"""

from __future__ import annotations

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.finding_helpers import doubt_files
from repowise.core.analysis.dead_code.mentions import Mentions
from repowise.core.analysis.dead_code.models import DeadCodeFindingData
from repowise.core.analysis.dead_code.name_occurrences import drop_path_loaded, named_by_path
from repowise.core.analysis.dead_code.risk_factors import (
    RISK_CAP_CONFIDENCE,
    WEAK_DOUBT_CONFIDENCE,
    Doubt,
)
from tests.unit.dead_code._helpers import _build_graph, _old_date


def _file(path: str, confidence: float = 1.0) -> DeadCodeFindingData:
    return DeadCodeFindingData(
        kind=DeadCodeKind.UNREACHABLE_FILE,
        file_path=path,
        symbol_name=None,
        symbol_kind=None,
        confidence=confidence,
        reason="File has no importers (in_degree=0)",
        last_commit_at=None,
        commit_count_90d=0,
        lines=1,
        evidence=[],
        safe_to_delete=True,
        primary_owner=None,
        age_days=None,
    )


def _clamp(path: str, source: dict[str, str]) -> DeadCodeFindingData:
    finding = _file(path)
    return _doubt(finding, source)


def _doubt(finding: DeadCodeFindingData, source: dict[str, str]) -> DeadCodeFindingData:
    # The file itself is indexed too: only a name no other file has names it alone.
    texts = {finding.file_path: b"", **{p: s.encode() for p, s in source.items()}}
    mentions = Mentions(texts)
    kept = drop_path_loaded([finding], mentions)
    assert kept == [finding], "the finding was dropped"
    doubt_files(kept, Doubt.NAMED_BY_PATH, named_by_path(kept, mentions))
    return finding


def test_a_file_already_under_the_review_tier_gets_the_line_and_keeps_its_number():
    finding = _file("src/loader.py", confidence=0.3)
    _doubt(finding, {"docs/usage.md": "See `src/loader.py`."})
    assert finding.confidence == 0.3
    assert "docs/usage.md" in finding.evidence[-1]


def _dropped(path: str, source: dict[str, str]) -> bool:
    return (
        drop_path_loaded([_file(path)], Mentions({p: s.encode() for p, s in source.items()})) == []
    )


def test_a_json_manifest_listing_example_files_caps_them():
    manifest = '{"examples": ["examples/basic/run.py", "./examples/advanced/run.py"]}'
    source = {"examples.json": manifest, "examples/basic/run.py": "print(1)\n"}
    for path in ("examples/basic/run.py", "examples/advanced/run.py"):
        finding = _clamp(path, source)
        assert finding.confidence == RISK_CAP_CONFIDENCE
        assert finding.safe_to_delete is False
        assert "examples.json" in finding.evidence[-1]


def test_a_build_script_running_a_python_file_by_path_drops_it():
    script = "#!/bin/sh\npython tools/codegen/emit.py > out.txt\n"
    assert _dropped("tools/codegen/emit.py", {"scripts/build.sh": script})


def test_a_ci_workflow_running_a_script_drops_it():
    workflow = "steps:\n  - run: python scripts/emit_sample_dsl.py --check\n"
    assert _dropped("scripts/emit_sample_dsl.py", {".github/workflows/ci.yml": workflow})


def test_dir_and_basename_with_extension_is_enough():
    finding = _clamp("src/pkg/loader.py", {"docs/usage.md": "See `pkg/loader.py`."})
    assert finding.confidence == RISK_CAP_CONFIDENCE


def test_a_build_output_path_names_its_source():
    pkg = '{"main": "src/cli/index.js"}'
    assert _dropped("src/cli/index.ts", {"package.json": pkg})


def test_a_bare_stem_never_matches():
    finding = _clamp("src/pkg/loader.py", {"README.md": "The loader reads config.\n"})
    assert finding.confidence == 1.0
    assert finding.safe_to_delete is True


@pytest.mark.parametrize("written", ["loader.py", "`other/loader.py`", "/srv/loader.py."])
def test_a_file_name_no_other_file_has_names_its_file(written):
    source = {"README.md": f"Run {written}\n"}
    finding = _clamp("src/pkg/loader.py", source)
    assert finding.confidence == RISK_CAP_CONFIDENCE
    assert "README.md" in finding.evidence[-1]
    # With two files of that name, only a path that fits this one counts.
    assert _clamp("src/pkg/loader.py", {**source, "lib/loader.py": ""}).confidence == 1.0


def test_a_file_name_alone_drops_nothing():
    # A workflow that runs a path is a use; the file name alone may be another file's.
    source = {".github/workflows/ci.yml": "run: python loader.py\n"}
    assert _clamp("src/pkg/loader.py", source).confidence == RISK_CAP_CONFIDENCE


def test_a_longer_file_name_sharing_the_prefix_is_not_a_mention():
    finding = _clamp("src/pkg/loader.py", {"a.md": "src/pkg/loader_v2.py"})
    assert finding.confidence == 1.0


def test_a_file_naming_itself_is_not_a_use():
    own = '"""Run as: python scripts/old_migrate.py"""\n'
    finding = _clamp("scripts/old_migrate.py", {"scripts/old_migrate.py": own})
    assert finding.confidence == 1.0


def test_a_truly_dead_file_through_the_analyzer_is_listed():
    g = _build_graph(
        nodes={
            "pkg/used.py": {"is_entry_point": True, "symbols": []},
            "pkg/old.py": {"symbols": []},
            "pkg/listed.py": {"symbols": []},
        },
    )
    old = {"commit_count_90d": 0, "last_commit_at": _old_date(400)}
    source = {
        "pkg/used.py": b"print('hi')\n",
        "pkg/old.py": b"x = 1\n",
        "pkg/listed.py": b"y = 2\n",
        "tox.yaml": b"files: [pkg/listed.py]\n",
    }
    report = DeadCodeAnalyzer(
        g,
        git_meta_map={"pkg/old.py": old, "pkg/listed.py": old},
        source_map=source,
    ).analyze(
        {
            "detect_unused_exports": False,
            "detect_unused_internals": False,
            "detect_zombie_packages": False,
            "min_confidence": 0.0,
        }
    )
    by_path = {f.file_path: f for f in report.findings if f.kind == DeadCodeKind.UNREACHABLE_FILE}
    # A whole file is review-only, however sure the analyzer is.
    assert by_path["pkg/old.py"].safe_to_delete is False
    assert by_path["pkg/old.py"].confidence == WEAK_DOUBT_CONFIDENCE
    assert by_path["pkg/listed.py"].confidence == RISK_CAP_CONFIDENCE
    assert by_path["pkg/listed.py"].safe_to_delete is False


def _export(path: str, name: str) -> DeadCodeFindingData:
    finding = _file(path)
    finding.kind = DeadCodeKind.UNUSED_EXPORT
    finding.symbol_name = name
    return finding


def test_a_relative_path_resolves_against_the_naming_files_directory():
    config = 'export default { test: { setupFiles: ["./vitest.setup.ts"] } }\n'
    assert _dropped("src/vitest.setup.ts", {"src/vitest.config.ts": config})


def test_a_setup_file_under_the_configs_root_dir_is_loaded():
    config = 'module.exports = { rootDir: "src", setupFilesAfterEnv: ["<rootDir>/setup.ts"] };\n'
    source = {"jest.config.js": config, "src/setup.ts": "beforeAll(() => {})\nexport const x = 1\n"}
    assert _dropped("src/setup.ts", source)
    finding = _export("src/setup.ts", "x")
    assert drop_path_loaded([finding], Mentions({p: s.encode() for p, s in source.items()})) == [
        finding
    ]


def test_a_root_dir_config_does_not_load_a_same_named_file_elsewhere():
    config = 'module.exports = { rootDir: "src", setupFilesAfterEnv: ["<rootDir>/setup.ts"] };\n'
    finding = _clamp("lib/setup.ts", {"jest.config.js": config})
    assert finding.confidence == 1.0


def test_a_config_without_root_dir_loads_the_file_its_root_dir_path_names():
    config = 'module.exports = { setupFilesAfterEnv: ["<rootDir>/test/setup.ts"] };\n'
    assert _dropped("test/setup.ts", {"jest.config.js": config})


def test_a_dot_root_dir_is_the_configs_own_directory():
    config = 'module.exports = { rootDir: ".", setupFiles: ["<rootDir>/setup.ts"] };\n'
    assert _dropped("web/setup.ts", {"web/jest.config.js": config})


def test_a_nested_configs_root_dir_resolves_against_the_configs_directory():
    config = 'module.exports = { rootDir: "src", setupFilesAfterEnv: ["<rootDir>/setup.ts"] };\n'
    assert _dropped("web/src/setup.ts", {"web/jest.config.js": config})


def test_a_relative_path_from_a_doc_is_capped_not_dropped():
    finding = _clamp("pkg/run.py", {"pkg/README.md": "Run `./run.py` by hand.\n"})
    assert finding.confidence == RISK_CAP_CONFIDENCE


def test_a_relative_path_never_reaches_a_sibling_directory():
    config = 'export default { test: { setupFiles: ["./vitest.setup.ts"] } }\n'
    finding = _clamp("web/vitest.setup.ts", {"src/vitest.config.ts": config})
    assert finding.confidence == 1.0


def test_the_changesets_changelog_module_and_its_exports_are_used():
    config = '{"changelog": "./changelog-config.js", "commit": false}\n'
    module = ".changeset/changelog-config.js"
    source = {
        ".changeset/config.json": config,
        module: "const getReleaseLine = async () => ''\nconst fns = { getReleaseLine }\n"
        "module.exports = fns\n",
    }
    findings = [_file(module), _export(module, "getReleaseLine")]
    assert drop_path_loaded(findings, Mentions({p: s.encode() for p, s in source.items()})) == []


def test_a_setup_file_a_config_runs_keeps_its_unused_exports():
    # vitest runs a setup file for its side effects; nothing reads its exports.
    config = 'export default { test: { setupFiles: ["./vitest.setup.ts"] } }\n'
    setup = "export function allowNetConnect() {}\nbeforeAll(() => {})\n"
    source = {"src/vitest.config.ts": config, "src/vitest.setup.ts": setup}
    finding = _export("src/vitest.setup.ts", "allowNetConnect")
    assert drop_path_loaded([finding], Mentions({p: s.encode() for p, s in source.items()})) == [
        finding
    ]


def test_an_export_a_manifest_lists_keeps_its_confidence():
    # A coverage omit list in pyproject.toml names a file without loading it.
    finding = _export("pkg/contrib/plugin.py", "setup")
    source = {"pyproject.toml": b'omit = ["*pkg/contrib/plugin.py"]\n'}
    assert drop_path_loaded([finding], Mentions(source)) == [finding]


def test_an_export_a_doc_names_by_path_keeps_its_confidence():
    finding = _export("src/lib/api.ts", "helper")
    source = {"docs/api.md": b"See src/lib/api.ts for the client.\n"}
    assert drop_path_loaded([finding], Mentions(source)) == [finding]
    assert finding.confidence == 1.0


def test_a_config_excluding_a_file_does_not_load_it():
    config = "export default { test: { coverage: { exclude: ['src/legacy.ts'] } } }\n"
    finding = _clamp("src/legacy.ts", {"vitest.config.ts": config})
    assert finding.confidence == RISK_CAP_CONFIDENCE  # a mention, not a load


def test_a_lint_config_ignoring_a_file_does_not_load_it():
    config = "export default [{ ignores: ['src/old.ts'] }]\n"
    assert not _dropped("src/old.ts", {"eslint.config.js": config})


def test_a_config_comment_does_not_load_a_file():
    config = "// removed ./src/gone.ts last release\nexport default { entry: ['src/index.ts'] }\n"
    assert not _dropped("src/gone.ts", {"tsup.config.ts": config})
    assert _dropped("src/index.ts", {"tsup.config.ts": config})


def test_a_bundler_config_that_is_also_a_runner_still_needs_a_load_key(monkeypatch):
    # A bundler config may count as a runner by name (a build file); a path it
    # only mentions in a comment must still not be read as loaded.
    from repowise.core.analysis.dead_code import name_occurrences

    monkeypatch.setattr(name_occurrences, "is_runner_file", lambda path: True)
    config = "// removed ./src/gone.ts last release\nexport default { entry: ['src/index.ts'] }\n"
    assert not _dropped("src/gone.ts", {"tsup.config.ts": config})
    assert _dropped("src/index.ts", {"tsup.config.ts": config})


def test_a_config_passing_a_file_path_to_a_plugin_loads_it():
    # repowise: packages/web/next.config.ts hands next-intl its request config.
    config = 'const withNextIntl = createNextIntlPlugin("./src/i18n/request.ts");\n'
    assert _dropped("packages/web/src/i18n/request.ts", {"packages/web/next.config.ts": config})


def test_a_plugin_path_argument_needs_a_path_not_a_bare_word():
    config = 'const plugin = makePlugin("request.ts");\n'
    assert not _dropped("request.ts", {"next.config.ts": config})


@pytest.mark.parametrize(
    "config",
    [
        # A path computed into a variable the ignore list then uses.
        'const legacy = path.resolve(__dirname, "src/old.ts");\n'
        "export default [{ ignores: [legacy] }];\n",
        'const files = glob.sync("src/old.ts");\n',
        'const text = fs.readFileSync("src/old.ts", "utf8");\n',
        'console.log("src/old.ts");\n',
        'export default [globalIgnores(["src/old.ts"]), globalIgnores("src/old.ts")];\n',
        # Nested: only the outer call is a config factory, neither is a plugin.
        'export default defineConfig(resolve("src/old.ts"));\n',
        "export default defineConfig({ ignores: [resolve('./src/old.ts')] });\n",
        # A plugin's second argument, or a path it computes with, is not its file.
        'export default somePlugin({}, "src/old.ts");\n',
        'export default somePlugin(resolve("src/old.ts"));\n',
        # Imported by require: an import edge answers that, not this rule.
        'const old = require("./src/old.ts");\n',
    ],
)
def test_a_path_a_config_only_computes_with_is_not_loaded(config):
    for name in ("eslint.config.js", "next.config.ts"):
        assert not _dropped("src/old.ts", {name: config})
        finding = _export("src/old.ts", "default")
        source = {name: config, "src/old.ts": "export default 1;\n"}
        assert drop_path_loaded([finding], Mentions({p: s.encode() for p, s in source.items()}))


def test_a_plugin_in_a_plugins_array_loads_its_path():
    config = 'export default { plugins: [mdxPlugin("./src/mdx-components.tsx")] };\n'
    assert _dropped("src/mdx-components.tsx", {"vite.config.ts": config})


@pytest.mark.parametrize(
    "config",
    [
        "const note = \"somePlugin('./src/old.ts')\";\n",
        "const note = 'somePlugin(\"./src/old.ts\")';\n",
        "const note = `somePlugin('./src/old.ts')`;\n",
    ],
)
def test_plugin_call_text_inside_a_string_is_not_a_load(config):
    assert not _dropped("src/old.ts", {"next.config.ts": config})
    # A real call after the literal still loads its file.
    assert _dropped("src/old.ts", {"next.config.ts": config + 'somePlugin("./src/old.ts");\n'})


# ---------------------------------------------------------------------------
# Files a shadcn-style component registry lists
# ---------------------------------------------------------------------------

REGISTRY_ROOT = "registry/new-york"
INTERNAL_REGISTRY = (
    'import { type Registry } from "shadcn/schema"\n\n'
    'export const internal: Registry["items"] = [\n'
    "  {\n"
    '    name: "sidebar-demo",\n'
    '    type: "registry:internal",\n'
    '    files: [{ path: "internal/sidebar-demo.tsx", type: "registry:internal" }],\n'
    "  },\n]\n"
)
BLOCKS_REGISTRY = (
    "export const blocks = [\n"
    "  {\n"
    '    name: "login-01",\n'
    '    type: "registry:block",\n'
    "    files: [\n"
    '      { path: "blocks/login-01/page.tsx", target: "app/login/page.tsx", type: "registry:page" },\n'
    "    ],\n"
    "  },\n]\n"
)
PAGE = "export default function Page() {\n  return null\n}\n\nexport const meta = {}\n"


def _registry_source() -> dict[str, str]:
    return {
        f"{REGISTRY_ROOT}/internal/_registry.ts": INTERNAL_REGISTRY,
        f"{REGISTRY_ROOT}/blocks/_registry.ts": BLOCKS_REGISTRY,
        f"{REGISTRY_ROOT}/internal/sidebar-demo.tsx": "export default function SidebarDemo() {}\n",
        f"{REGISTRY_ROOT}/blocks/login-01/page.tsx": PAGE,
    }


def test_a_file_a_registry_lists_one_folder_up_is_dropped():
    assert _dropped(f"{REGISTRY_ROOT}/internal/sidebar-demo.tsx", _registry_source())


def test_a_file_a_registry_lists_two_folders_below_the_root_is_dropped():
    assert _dropped(f"{REGISTRY_ROOT}/blocks/login-01/page.tsx", _registry_source())


def test_a_registry_path_relative_to_the_module_itself_is_dropped():
    source = {
        "registry/_registry.ts": (
            'export const ui = [{ name: "button", type: "registry:ui", '
            'files: [{ path: "ui/button.tsx" }] }]\n'
        ),
        "registry/ui/button.tsx": "export default function Button() {}\n",
    }
    assert _dropped("registry/ui/button.tsx", source)


def test_a_registry_listed_file_loses_its_default_export_and_keeps_the_others():
    source = {p: s.encode() for p, s in _registry_source().items()}
    page = f"{REGISTRY_ROOT}/blocks/login-01/page.tsx"
    default, other = _export(page, "Page"), _export(page, "meta")
    assert drop_path_loaded([_file(page), default, other], Mentions(source)) == [other]


def test_a_registry_path_that_resolves_in_two_folders_keeps_the_cap():
    # ``internal/sidebar-demo.tsx`` exists under the registry root and under
    # the module's own folder: which one the build reads is not guessed.
    source = _registry_source()
    twin = f"{REGISTRY_ROOT}/internal/internal/sidebar-demo.tsx"
    source[twin] = "export default function Twin() {}\n"
    for path in (f"{REGISTRY_ROOT}/internal/sidebar-demo.tsx", twin):
        assert _clamp(path, source).confidence == RISK_CAP_CONFIDENCE


def test_a_registry_path_that_resolves_nowhere_drops_nothing():
    source = {
        f"{REGISTRY_ROOT}/internal/_registry.ts": INTERNAL_REGISTRY.replace(
            "internal/sidebar-demo.tsx", "gone/sidebar-demo.tsx"
        ),
        "elsewhere/gone/sidebar-demo.tsx": "export default function SidebarDemo() {}\n",
    }
    finding = _clamp("elsewhere/gone/sidebar-demo.tsx", source)
    assert finding.confidence == RISK_CAP_CONFIDENCE


@pytest.mark.parametrize(
    "module",
    [
        # the same shape with no registry type: somebody else's list of files
        'export const pages = [{ name: "sidebar-demo", type: "page", '
        'files: [{ path: "internal/sidebar-demo.tsx" }] }]\n',
        'export const pages = [{ name: "sidebar-demo", '
        'files: [{ path: "internal/sidebar-demo.tsx" }] }]\n',
        # a registry type on a neighbouring item does not lend itself
        'export const items = [{ name: "a", type: "registry:ui", files: [] }, '
        '{ name: "b", files: [{ path: "internal/sidebar-demo.tsx" }] }]\n',
        # commented out, or only mentioned in a string
        '// { type: "registry:ui", files: [{ path: "internal/sidebar-demo.tsx" }] }\n'
        "export const items = []\n",
        "export const note = "
        """'{ type: "registry:ui", files: [{ path: "internal/sidebar-demo.tsx" }] }'\n""",
    ],
    ids=["other-type", "no-type", "neighbour-item", "comment", "string"],
)
def test_an_object_that_is_not_a_registry_item_keeps_the_cap(module):
    source = {
        f"{REGISTRY_ROOT}/internal/_registry.ts": module,
        f"{REGISTRY_ROOT}/internal/sidebar-demo.tsx": "export default function SidebarDemo() {}\n",
    }
    finding = _clamp(f"{REGISTRY_ROOT}/internal/sidebar-demo.tsx", source)
    assert finding.confidence == RISK_CAP_CONFIDENCE
    assert finding.safe_to_delete is False


def test_a_doc_naming_a_registry_file_still_only_caps_it():
    source = {
        "docs/blocks.md": "See `registry/new-york/internal/sidebar-demo.tsx`.\n",
        f"{REGISTRY_ROOT}/internal/sidebar-demo.tsx": "export default function SidebarDemo() {}\n",
    }
    assert _clamp(f"{REGISTRY_ROOT}/internal/sidebar-demo.tsx", source).confidence == (
        RISK_CAP_CONFIDENCE
    )


def test_a_registry_path_that_climbs_out_or_is_absolute_is_ignored():
    for path in ("../ui/button.tsx", "/registry/ui/button.tsx"):
        source = {
            "registry/items/_registry.ts": (
                f'export const ui = [{{ type: "registry:ui", files: [{{ path: "{path}" }}] }}]\n'
            ),
            "registry/ui/button.tsx": "export default function Button() {}\n",
        }
        assert not _dropped("registry/ui/button.tsx", source)
