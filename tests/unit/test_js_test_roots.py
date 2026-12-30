"""Where a JS/TS runner collects from, read from Vitest and Jest config files."""

from __future__ import annotations

import json

import pytest

from repowise.core.js_test_roots import js_test_config, read_js_test_roots

_VITEST_CONFIG = (
    'export default defineConfig({ test: { include: ["**/*.vitest.ts", "**/*.eval.ts"] } });\n'
)
_JEST_CONFIG = 'module.exports = { testMatch: ["<rootDir>/src/**/*.custom.ts"] };\n'
_JEST_REGEX_CONFIG = 'module.exports = { testRegex: ".*\\\\.eval\\\\.ts$" };\n'
_PACKAGE_JSON = '{"name": "app", "jest": {"testMatch": ["<rootDir>/src/**/*.test-custom.ts"]}}\n'


@pytest.mark.parametrize(
    ("files", "path", "expected"),
    [
        ({"vitest.config.ts": _VITEST_CONFIG}, "core/stream/charStream.vitest.ts", True),
        ({"vitest.config.ts": _VITEST_CONFIG}, "evals/model.eval.ts", True),
        ({"vitest.config.ts": _VITEST_CONFIG}, "core/stream/charStream.ts", False),
        ({"jest.config.js": _JEST_CONFIG}, "src/sub/foo.custom.ts", True),
        ({"jest.config.js": _JEST_CONFIG}, "other/foo.custom.ts", False),
        ({"jest.config.js": _JEST_REGEX_CONFIG}, "src/prompt.eval.ts", True),
        ({"jest.config.js": _JEST_REGEX_CONFIG}, "src/prompt.ts", False),
        ({"package.json": _PACKAGE_JSON}, "src/api.test-custom.ts", True),
        ({"package.json": _PACKAGE_JSON}, "lib/api.test-custom.ts", False),
        # Spread or variable yields None (unknown)
        (
            {
                "vitest.config.ts": 'export default defineConfig({ test: { include: [...base, "**/*.ts"] } });\n'
            },
            "src/a.ts",
            None,
        ),
        (
            {
                "vitest.config.ts": "export default defineConfig({ test: { include: myPatterns } });\n"
            },
            "src/a.ts",
            None,
        ),
        ({"jest.config.js": "module.exports = { testMatch: getMatches() };\n"}, "src/a.ts", None),
        # vite.config without test block has no opinion
        (
            {"vite.config.ts": "export default defineConfig({ plugins: [] });\n"},
            "src/a.vitest.ts",
            None,
        ),
        # no config anywhere
        ({}, "src/a.vitest.ts", None),
    ],
)
def test_collects_follows_the_config(files, path, expected) -> None:
    assert read_js_test_roots(files.items()).collects(path) is expected


def _scripts(**scripts: str) -> str:
    return json.dumps({"scripts": scripts})


@pytest.mark.parametrize(
    "script",
    [
        "xo && node --test",
        "c8 node --test",
        "node --import tsx --test",
        "node --enable-source-maps --env-file .env --test-reporter spec --test",
        "tsx --test --test-reporter=spec",
        'concurrently "node --test" "tsc -w"',
    ],
)
def test_a_script_running_nodes_runner_collects_its_default_names(script: str) -> None:
    roots = read_js_test_roots([("package.json", _scripts(test=script))])
    for path in ("test.js", "lib/test.mjs", "lib/parse-test.cjs", "lib/test-parse.ts"):
        assert roots.collects(path) is True, path
    for path in ("index.js", "lib/latest.js", "lib/contest.js", "lib/testing.js"):
        assert roots.collects(path) is False, path


@pytest.mark.parametrize("script", ["xo && ava && tsd", "nyc ava --serial"])
def test_a_script_running_ava_collects_its_default_names(script: str) -> None:
    roots = read_js_test_roots([("package.json", _scripts(test=script))])
    for path in ("test.js", "src/test.js", "source/test.mjs", "lib/test-parse.js"):
        assert roots.collects(path) is True, path
    for path in ("index.js", "lib/test.js", "lib/parse-test.js", "test.ts"):
        assert roots.collects(path) is False, path


@pytest.mark.parametrize(
    "script",
    [
        "node test.js",
        "node build.js --test",
        "node --enable-source-maps scripts/build.js --test",
        "node --test-only build.js --test",
        "mocha",
        "tsc",
    ],
)
def test_a_script_running_neither_has_no_opinion(script: str) -> None:
    assert read_js_test_roots([("package.json", _scripts(test=script))]).collects("test.js") is None


def test_a_script_counts_beside_a_jest_config_and_for_its_own_folder_only() -> None:
    script = ("app/package.json", _scripts(unit="node --test"))
    for jest in (_JEST_CONFIG, "module.exports = { testMatch: getMatches() };\n"):
        roots = read_js_test_roots([script, ("app/jest.config.js", jest)])
        assert roots.collects("app/lib/test.js") is True
        assert not roots.collects("app/lib/index.js")
    assert read_js_test_roots([script]).collects("other/test.js") is None

    both = json.dumps({"scripts": {"unit": "node --test"}, "jest": {"testMatch": ["**/*.it.js"]}})
    roots = read_js_test_roots([("package.json", both)])
    assert roots.collects("a.it.js") is True
    assert roots.collects("test.js") is True


def test_a_script_counts_beside_a_jest_key_that_names_no_tests() -> None:
    package = {"scripts": {"unit": "node --test"}, "jest": {"testEnvironment": "node"}}
    root = ("jest.config.json", '{"testMatch": ["**/*.it.js"]}')
    roots = read_js_test_roots([root, ("app/package.json", json.dumps(package))])
    assert roots.collects("app/test.js") is True
    # What that Jest key collects stays unknown, so it still hides the config above it.
    assert not roots.collects("app/a.it.js")
    assert roots.collects("a.it.js") is True


def test_nested_config_anchored_to_its_own_directory() -> None:
    roots = read_js_test_roots(
        [
            (
                "packages/core/vitest.config.ts",
                'export default defineConfig({ test: { include: ["**/*.vitest.ts"] } });\n',
            ),
            (
                "packages/evals/vitest.config.ts",
                'export default defineConfig({ test: { include: ["**/*.eval.ts"] } });\n',
            ),
        ]
    )
    # Core vitest config collects its own *.vitest.ts but not evals
    assert roots.collects("packages/core/stream/charStream.vitest.ts") is True
    assert roots.collects("packages/core/stream/charStream.eval.ts") is False

    # Evals vitest config collects its own *.eval.ts but not vitest
    assert roots.collects("packages/evals/prompt.eval.ts") is True
    assert roots.collects("packages/evals/prompt.vitest.ts") is False

    # Other package is not governed by either
    assert roots.collects("packages/other/charStream.vitest.ts") is None


def test_package_json_with_jest_key_in_package_directory() -> None:
    roots = read_js_test_roots(
        [
            (
                "packages/app/package.json",
                '{"name": "app", "jest": {"testMatch": ["<rootDir>/tests/**/*.it.ts"]}}\n',
            ),
        ]
    )
    assert roots.collects("packages/app/tests/integration.it.ts") is True
    assert roots.collects("packages/app/src/index.ts") is False
    assert roots.collects("packages/other/tests/integration.it.ts") is None


def test_options_extracted_from_parsed_package_json() -> None:
    parsed = {"name": "app", "jest": {"testMatch": ["<rootDir>/spec/**/*.ts"]}}
    assert js_test_config("package.json", json.dumps(parsed))[1] == {
        "patterns": ("spec/**/*.ts",),
        "regexes": (),
    }
    assert js_test_config("README.md", "hello") == (False, None)


def test_a_manifest_that_does_not_parse_leaves_its_folder_unknown() -> None:
    root = ("jest.config.json", '{"testMatch": ["**/*.it.ts"]}')
    jest = '{"jest": {"testMatch": ["**/*.unit.ts"]}'
    broken = read_js_test_roots([root, ("app/package.json", jest)])
    assert broken.collects("app/a.it.ts") is None
    assert broken.collects("b.it.ts") is True
    # A byte order mark is no error.
    marked = read_js_test_roots([root, ("app/package.json", "\ufeff" + jest + "}")])
    assert marked.collects("app/a.unit.ts") is True
    # Nor does a broken manifest without a Jest key hide the config above it.
    for text in ('{"name": ', "[]"):
        other = read_js_test_roots([root, ("app/package.json", text)])
        assert other.collects("app/a.it.ts") is True


def test_a_test_key_inside_a_plugin_option_is_not_the_test_block() -> None:
    config = (
        "export default defineConfig({\n"
        '  plugins: [foo({ test: { include: ["src/**/*.ts"] } })],\n'
        '  test: { include: ["**/*.vitest.ts"] },\n'
        "});\n"
    )
    roots = read_js_test_roots([("vitest.config.ts", config)])
    assert roots.collects("src/a.vitest.ts") is True
    assert roots.collects("src/a.ts") is False


def _vitest(*include: str):
    quoted = ", ".join(f'"{p}"' for p in include)
    return read_js_test_roots(
        [
            (
                "vitest.config.ts",
                f"export default defineConfig({{ test: {{ include: [{quoted}] }} }});\n",
            )
        ]
    )


def test_a_single_star_stays_inside_one_path_segment() -> None:
    roots = _vitest("src/*.ts")
    assert roots.collects("src/a.ts") is True
    assert roots.collects("src/a/b.ts") is False
    assert _vitest("src/*").collects("src/a/b.ts") is False


def test_a_globstar_spans_zero_or_more_segments() -> None:
    roots = _vitest("**/*.vitest.ts")
    assert roots.collects("a.vitest.ts") is True
    assert roots.collects("core/stream/charStream.vitest.ts") is True
    assert roots.collects("core/stream/charStream.ts") is False


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/a.spec.tsx", True),
        ("src/a.test.js", True),
        ("src/test.js", True),
        ("src/a.test.jsx", True),
        ("src/atest.js", False),
        ("src/a.test.css", False),
    ],
)
def test_jest_default_extglob_pattern(path, expected) -> None:
    roots = read_js_test_roots(
        [
            (
                "jest.config.js",
                'module.exports = { testMatch: ["**/?(*.)+(spec|test).[jt]s?(x)"] };\n',
            )
        ]
    )
    assert roots.collects(path) is expected


def test_the_longer_jest_default_is_read() -> None:
    roots = _vitest("**/?(*.)+(spec|test).?([mc])[jt]s?(x)")
    assert roots.collects("src/a.test.ts") is roots.collects("src/a.spec.mts") is True


def test_a_negation_pattern_excludes() -> None:
    roots = _vitest("**/*.vitest.ts", "!legacy/**")
    assert roots.collects("src/a.vitest.ts") is True
    assert roots.collects("legacy/a.vitest.ts") is False


def test_an_unsupported_negated_extglob_promotes_nothing() -> None:
    assert _vitest("src/!(x).ts").collects("src/a.ts") is False


@pytest.mark.parametrize("test", ["readConfig()", "{ ...options }", "{ projects: otherProjects }"])
def test_unknown_nested_vitest_config_stops_ancestor_promotion(test: str) -> None:
    roots = read_js_test_roots(
        [
            (
                "vitest.config.ts",
                'export default defineConfig({ test: { include: ["**/*.ts"] } });',
            ),
            ("nested/vitest.config.ts", f"export default defineConfig({{ test: {test} }});"),
        ]
    )
    assert roots.collects("prod.ts") is True
    assert roots.collects("nested/prod.ts") is None


def test_inline_vitest_projects_use_their_own_roots() -> None:
    config = """
export default defineConfig({
  test: { projects: [{ root: "packages/app", test: { include: ["src/**/*.ts"] } }] }
})
"""
    roots = read_js_test_roots([("vitest.config.ts", config)])
    assert roots.collects("packages/app/src/unit/app.ts") is True
    assert roots.collects("src/unit/app.ts") is False


@pytest.mark.parametrize(
    "narrows",
    [
        'projects: [{ rootDir: "packages/app", testMatch: ["<rootDir>/src/**/*.ts"] }]',
        'roots: ["<rootDir>/checks"]',
        'testPathIgnorePatterns: ["/src/"]',
        '["testMatch"]: patterns()',
    ],
)
def test_a_jest_setting_that_narrows_the_tests_makes_the_config_unknown(narrows: str) -> None:
    config = f'module.exports = {{ testMatch: ["**/*.ts"], {narrows} }};'
    assert read_js_test_roots([("jest.config.js", config)]).collects("src/app.ts") is None


def test_a_vitest_dir_makes_the_config_unknown() -> None:
    config = 'export default defineConfig({ test: { dir: "tests", include: ["**/*.ts"] } });'
    assert read_js_test_roots([("vitest.config.ts", config)]).collects("src/health.ts") is None


def test_a_jest_negation_reads_the_root_token() -> None:
    config = 'module.exports = { testMatch: ["**/*.ts", "!<rootDir>/src/**"] };'
    roots = read_js_test_roots([("jest.config.js", config)])
    assert (roots.collects("checks/a.ts"), roots.collects("src/a.ts")) == (True, False)


def test_both_runners_of_one_folder_collect() -> None:
    jest = {"jest": {"testMatch": ["**/*.eval.ts"]}}
    roots = read_js_test_roots(
        [
            ("vitest.config.ts", 'export default { test: { include: ["**/*.vitest.ts"] } };'),
            ("package.json", json.dumps(jest)),
        ]
    )
    assert roots.collects("src/a.vitest.ts") is roots.collects("src/a.eval.ts") is True


@pytest.mark.parametrize(
    "options",
    [{"testMatch": ["src/[z-a].ts"]}, {"testRegex": "a{4294967296}"}, {"testRegex": "[z-a]"}],
)
def test_a_pattern_that_does_not_compile_collects_nothing(options: dict) -> None:
    roots = read_js_test_roots([("jest.config.json", json.dumps(options))])
    assert roots.collects("src/a.ts") is False


def test_a_negation_that_does_not_compile_promotes_nothing() -> None:
    assert _vitest("**/*.ts", "![z-a].ts").collects("src/a.ts") is False


def test_vitest_ignores_the_root_include_beside_projects() -> None:
    config = """
export default defineConfig({
  test: { include: ["**/*.ts"], projects: [{ root: "app", test: { include: ["*.eval.ts"] } }] }
})
"""
    roots = read_js_test_roots([("vitest.config.ts", config)])
    assert roots.collects("app/a.eval.ts") is True
    assert roots.collects("src/a.ts") is False


def test_a_test_regex_sees_a_slash_before_the_first_folder() -> None:
    config = 'module.exports = { testRegex: "/checks/.*\\\\.ts$" };\n'
    roots = read_js_test_roots([("jest.config.js", config)])
    assert roots.collects("checks/a.ts") is True


@pytest.mark.timeout(10)
@pytest.mark.parametrize(
    "regex",
    ["(a+)+$", "(a|a)*$", ".*.*.*.*b$", "a?" * 40 + "a" * 40, "(a|a)" * 30 + "b", "a{1,99}" * 9, "(?x)(a+) +$", ".*.*(a?|a?)" + "a" * 60 + "Z"],
)
def test_a_regex_that_could_run_for_ever_collects_nothing(regex: str) -> None:
    roots = read_js_test_roots([("jest.config.json", json.dumps({"testRegex": regex}))])
    assert roots.collects("a" * 200 + ".ts") is False


@pytest.mark.timeout(10)
@pytest.mark.parametrize(
    "glob",
    [
        "{a,b}" * 30 + ".ts",
        "*(a|a|aa)" * 3 + "b",
        "*a" * 40,
        "*a" * 6 + "b",
        "**a" * 3 + "b",
        "+(*a)b",
        "+(+(+(+(a))))b",
        "**/" * 6 + "b",
        "{" * 5000,
        "a/" * 5000 + "*.ts",
        "!" * 5000 + "<rootDir>/a.ts",
    ],
)
def test_a_glob_that_could_grow_for_ever_collects_nothing(glob: str) -> None:
    assert _vitest(glob).collects("a" * 200 + ".ts") is False


@pytest.mark.parametrize(
    "regex",
    [
        r"(/__tests__/.*|(\.|/)(test|spec))\.[jt]sx?$",
        r".*\.e2e-spec\.ts$",
        r"^.+\.check\.tsx?$",
        r".*\.(check|spec)\..*$",
    ],
)
def test_the_usual_test_regexes_are_read(regex: str) -> None:
    roots = read_js_test_roots([("jest.config.json", json.dumps({"testRegex": regex}))])
    assert any(
        roots.collects(p) for p in ("src/__tests__/a.ts", "src/a.e2e-spec.ts", "src/a.check.ts")
    )
