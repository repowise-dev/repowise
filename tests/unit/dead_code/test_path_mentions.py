"""An unreachable file another file names by path is not deletion-ready.

A build script that reads a file by path, or a JSON manifest that lists it,
uses the file without an import edge. The pass caps such a finding to the
review tier, and drops it when a CI workflow, build file, manifest or shell
script names it; it never matches on a bare stem, and a file nobody names
keeps its confidence.
"""

from __future__ import annotations

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer, DeadCodeKind
from repowise.core.analysis.dead_code.models import DeadCodeFindingData
from repowise.core.analysis.dead_code.name_occurrences import clamp_path_mentions
from repowise.core.analysis.dead_code.risk_factors import RISK_CAP_CONFIDENCE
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
    kept = clamp_path_mentions([finding], {p: s.encode() for p, s in source.items()})
    assert kept == [finding], "the finding was dropped"
    return finding


def _dropped(path: str, source: dict[str, str]) -> bool:
    return clamp_path_mentions([_file(path)], {p: s.encode() for p, s in source.items()}) == []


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
    # "loader" and "loader.py" alone name a file in any directory.
    source = {"README.md": "The loader reads config. loader.py is old.\n"}
    finding = _clamp("src/pkg/loader.py", source)
    assert finding.confidence == 1.0
    assert finding.safe_to_delete is True


def test_a_longer_file_name_sharing_the_prefix_is_not_a_mention():
    finding = _clamp("src/pkg/loader.py", {"a.md": "src/pkg/loader_v2.py"})
    assert finding.confidence == 1.0


def test_a_file_naming_itself_is_not_a_use():
    own = '"""Run as: python scripts/old_migrate.py"""\n'
    finding = _clamp("scripts/old_migrate.py", {"scripts/old_migrate.py": own})
    assert finding.confidence == 1.0


def test_a_truly_dead_file_through_the_analyzer_keeps_full_confidence():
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
    assert by_path["pkg/old.py"].confidence == 1.0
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
    assert clamp_path_mentions(findings, {p: s.encode() for p, s in source.items()}) == []


def test_a_setup_file_a_config_runs_keeps_its_unused_exports():
    # vitest runs a setup file for its side effects; nothing reads its exports.
    config = 'export default { test: { setupFiles: ["./vitest.setup.ts"] } }\n'
    setup = "export function allowNetConnect() {}\nbeforeAll(() => {})\n"
    source = {"src/vitest.config.ts": config, "src/vitest.setup.ts": setup}
    finding = _export("src/vitest.setup.ts", "allowNetConnect")
    assert clamp_path_mentions([finding], {p: s.encode() for p, s in source.items()}) == [finding]


def test_an_export_a_manifest_lists_keeps_its_confidence():
    # A coverage omit list in pyproject.toml names a file without loading it.
    finding = _export("pkg/contrib/plugin.py", "setup")
    source = {"pyproject.toml": b'omit = ["*pkg/contrib/plugin.py"]\n'}
    assert clamp_path_mentions([finding], source) == [finding]


def test_an_export_a_doc_names_by_path_keeps_its_confidence():
    finding = _export("src/lib/api.ts", "helper")
    source = {"docs/api.md": b"See src/lib/api.ts for the client.\n"}
    assert clamp_path_mentions([finding], source) == [finding]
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
        assert clamp_path_mentions([finding], {p: s.encode() for p, s in source.items()})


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


def test_jest_non_root_rootdir_setup_file_is_loaded():
    config = 'module.exports = { rootDir: "src", setupFilesAfterEnv: ["<rootDir>/setup.ts"] };\n'
    assert _dropped("src/setup.ts", {"jest.config.js": config})
    assert _dropped("pkg/src/setup.ts", {"pkg/jest.config.js": config})
    # Without a matching rootDir, a setup file in another directory is not dropped.
    assert not _dropped("other/setup.ts", {"jest.config.js": config})
    # Multi-project config with distinct rootDir entries keeps package-directory fallback
    # instead of cross-loading setup files between projects.
    multi = (
        "module.exports = { projects: ["
        '{ rootDir: "packages/a", setupFiles: ["<rootDir>/setup.ts"] }, '
        '{ rootDir: "packages/b", setupFiles: ["<rootDir>/setup.ts"] }'
        "] };\n"
    )
    assert not _dropped("packages/a/setup.ts", {"jest.config.js": multi})
    assert not _dropped("packages/b/setup.ts", {"jest.config.js": multi})
    assert _dropped("setup.ts", {"jest.config.js": multi})
    # Computed rootDir must not treat the first string argument as rootDir.
    computed = (
        'module.exports = { rootDir: path.join(__dirname, "packages", "app"), '
        'setupFiles: ["<rootDir>/setup.ts"] };\n'
    )
    assert not _dropped("packages/x/packages/setup.ts", {"packages/x/jest.config.js": computed})
    # A directory starting with two dots (e.g. "..cache") is not a parent reference.
    dotdot_cache = (
        'module.exports = { rootDir: "..cache", setupFilesAfterEnv: ["<rootDir>/setup.ts"] };\n'
    )
    assert _dropped("..cache/setup.ts", {"jest.config.js": dotdot_cache})
