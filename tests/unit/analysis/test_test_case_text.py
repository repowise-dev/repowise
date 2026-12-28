"""A test file its name does not give away is one when its text holds a case."""

from __future__ import annotations

import pytest

from repowise.core.analysis.test_case_text import content_decides, holds_test_case
from repowise.core.analysis.test_collection import Checkout, empty_result, select
from repowise.core.analysis.test_selection import TestSelectionConfig
from repowise.core.pytest_roots import read_pytest_roots

_CASES = {
    "tests/lib/rules/inline.js": "new RuleTester({ env: 1 }).run('inline', rule, {})\n",
    "src/Shop.Tests/Spelled.cs": "class Spelled { [FactAttribute] void A() {} }\n",
    "src/test/java/shop/Spelled.java": "class Spelled {\n  @org.junit.Test public void a() {}\n}\n",
    "tests/split.cpp": "TEST\n(Cart, Adds) {}\n",
    "tests/gated.rs": "#[cfg(test)] #[test] fn works() {}\n",
    "test/app.js": "describe('app', () => {\n  it('listens', () => {})\n})\n",
    "test/inline.js": "describe('app', () => { it.only(`listens`, run) })\n",
    "__tests__/base.ts": "test.each([1, 2])('adds %d', (n) => {})\n",
    "tests/lib/rules/eqeqeq.js": "const ruleTester = new RuleTester()\nruleTester.run('eqeqeq', rule, {})\n",
    "test/globs.js": "const files = 'src/**/*.js'\nit('finds them', () => {})\n",
    "test/loops.js": "for (const title of titles) {\n  it(title, () => {})\n}\n",
    "test/quoted.js": "const s = `\n  it('in a string', run)\n`\nif (s) it('runs', () => {})\n",
    "test/legacy.js": "QUnit.test('adds', (assert) => {})\n",
    "src/Shop.Tests/OneLine.cs": 'class OneLine { [Trait("a", "b"), Fact] void A() {} }\n',
    "tests/wasm.rs": "#[wasm_bindgen_test]\nfn runs() {}\n",
    "app/tests/split_tests.py": "class Cart(\n    TestCase,\n):\n    size = 1\n\n    async def test_a(self): pass\n",
    "tests/build.rs": "#[test]\nfn builds() {}\n",
    "tests/serve.rs": '#[tokio::test(flavor = "multi_thread")]\nasync fn serves() {}\n',
    "src/Shop.Tests/CartTester.cs": "public class CartTester {\n  [Fact]\n  public void Adds() {}\n}\n",
    "src/Shop.Tests/OnlineCart.cs": '  [SkippableTheory, InlineData("a")]\n  public void Adds() {}\n',
    "src/test/java/shop/CartChecks.java": "class CartChecks {\n  @Test void adds() {}\n}\n",
    "src/test/kotlin/shop/CartChecks.kt": "class CartChecks {\n  @Test\n  fun adds() {}\n}\n",
    "tests/cart_checks.cc": "TEST_F(Cart, Adds) {}\n",
    "app/tests/cart_tests.py": "class CartTests(TestCase):\n    def test_adds(self): pass\n",
}
_HELPERS = {
    "test/rules.js": "const ruleTester = new RuleTester()\nmodule.exports = ruleTester\n",
    "test/each.js": "module.exports = {}\ntest.each = factory\n",
    "test/data.js": "module.exports = { test: (v) => /x/.test(v) }\n",
    "test/matcher.js": "class Matcher {\n  test(value) {\n    return value\n  }\n}\n",
    "test/notes.js": "// it('used to listen', () => {})\nmodule.exports = 1\n",
    "test/notes2.js": "/*\n it('used to listen', () => {})\n*/\nmodule.exports = 1 // done; it('was here')\n",
    "test/template.js": "module.exports = `\n  it('in a string', run)\n`\n",
    "test/text.js": "const sample = '; it(\"example\", run)'\nmodule.exports = sample\n",
    "src/Shop.Tests/Source.cs": 'class Source {\n  string Code = @"\n  [Fact]\n";\n}\n',
    "tests/config.py": "class TestingConfig:\n    def test_x(self): pass\n",
    "tests/after.py": "class CartTests: pass\n\nclass Shop:\n    def test_drive(self): pass\n",
    "tests/models.py": "class Article(Model):\n    def test_from_model(self): pass\n",
    "tests/template.py": 'SOURCE = """\ndef test_generated(): pass\n"""\n',
    "tests/common.rs": "#[cfg(test)]\nmod inner {}\n",
    "src/Shop.Tests/CartBuilder.cs": "/*\n  [Fact]\n*/\n[Serializable]\nclass CartBuilder {}\n",
    "src/test/java/shop/EachCart.java": "@ParameterizedTest\n@Retention(RUNTIME)\n@interface EachCart {}\n",
    "src/test/java/shop/Carts.java": "class Carts {\n  @Testable int size;\n}\n",
    "tests/cart_data.py": "def build_cart(): pass\n",
}


@pytest.mark.parametrize("path", _CASES)
def test_a_case_in_the_text_makes_the_file_a_test(path: str) -> None:
    assert content_decides(path)
    assert holds_test_case(path, _CASES[path])


@pytest.mark.parametrize("path", _HELPERS)
def test_a_helper_stays_a_helper(path: str) -> None:
    assert not holds_test_case(path, _HELPERS[path])


@pytest.mark.parametrize(
    "path",
    [
        "src/app.js",  # production
        "tests/helpers/shared.js",  # scaffolding
        "tests/fixtures/sample.py",
        "tests/__init__.py",
        "pkg/tests/cart.go",  # Go, Ruby and PHP runners go by the name
        "test/cart.rb",
    ],
)
def test_the_text_is_not_asked(path: str) -> None:
    assert not content_decides(path)


@pytest.mark.timeout(20)
@pytest.mark.parametrize(
    "text",
    [
        ("src/test/java/A.java", "@a() " * 40_000),
        ("src/test/java/A.java", ";@a(" * 40_000),
        ("tests/a.py", "class TestA: pass\n" * 20_000),
        ("test/a.js", "ruleTester" * 20_000),
        ("src/Shop.Tests/A.cs", ";[a.a.a," * 20_000),
        ("tests/a.rs", "]#[a::" * 20_000),
    ],
    ids=lambda t: f"{t[0]}:{t[1][:6]}",
)
def test_a_hostile_file_is_read_in_linear_time(text: tuple[str, str]) -> None:
    assert not holds_test_case(*text)


def test_pytest_config_has_the_last_word_on_a_python_file() -> None:
    default = read_pytest_roots([("pytest.ini", "[pytest]\naddopts = -q\n")])
    assert not content_decides("tests/cart_tests.py", default)
    narrow = read_pytest_roots([("pytest.ini", "[pytest]\npython_files = check_*.py\n")])
    assert not content_decides("tests/cart_tests.py", narrow)
    assert content_decides("tests/check_cart.py", narrow)
    assert content_decides("test/app.js", narrow)


def test_a_bare_test_function_needs_a_config_that_collects_its_file() -> None:
    helper = "def test_client(app):\n    return app\n"
    unconfigured = read_pytest_roots(())
    assert not holds_test_case("tests/utils.py", helper, unconfigured)
    assert holds_test_case(
        "tests/utils.py", "class CartTests(TestCase):\n    def test_a(self): ...\n", unconfigured
    )
    assert holds_test_case(
        "tests/utils.py", "class TestCart(TestCase):\n    def test_a(self): ...\n", unconfigured
    )
    mixin = "class CartTests:\n    def test_client(self): ...\n"
    assert not holds_test_case("tests/base.py", mixin, unconfigured)
    collected = read_pytest_roots([("pytest.ini", "[pytest]\npython_files = *.py\n")])
    assert holds_test_case("tests/utils.py", helper, collected)


@pytest.mark.parametrize("path", ["vendor/lib/test/a.js", "third_party/x/tests/a.cc"])
def test_a_vendored_file_is_never_decided_by_its_text(path: str) -> None:
    assert not content_decides(path)


def _checkout(texts: dict[str, str]) -> Checkout:
    return Checkout(
        tracked=sorted(texts),
        pytest_texts=[],
        roots=read_pytest_roots(()),
        read=texts.get,
        exists=texts.__contains__,
    )


def _change(*files: str):
    from types import SimpleNamespace

    return SimpleNamespace(files=dict.fromkeys(files), deleted=set(), label="HEAD")


def _select(checkout: Checkout, change, inferred: dict[str, list[str]]):
    return _decide(checkout, change, _result(checkout, change, inferred))


def _result(checkout: Checkout, change, inferred: dict[str, list[str]]) -> dict:
    result = empty_result(len(change.files))
    result.update(no_index=False, graph_error=None, index_problem=None, index_gap=[])
    result["placed_tests"] = set(checkout.tracked)
    result["inferred"] = [
        {"source_file": source, "test_file": t, "via": "import-graph"}
        for source, tests in inferred.items()
        for t in tests
    ]
    return result


def _decide(checkout: Checkout, change, result: dict):
    from types import SimpleNamespace

    plan = SimpleNamespace(namers={}, scopes={}, project_dirs=frozenset())
    return select(change, result, TestSelectionConfig(), checkout, plan)


def test_the_selection_runs_a_test_only_its_text_shows() -> None:
    texts = {**_CASES, **_HELPERS, "src/app.js": "x", "tests/test_a.py": "def test_a(): pass\n"}
    checkout = _checkout(texts)
    assert checkout.tests == (sorted([*_CASES, "tests/test_a.py"]), [])
    selection = _select(checkout, _change("src/app.js"), {"src/app.js": ["test/app.js"]})
    assert selection.test_files == ("test/app.js",)
    # A subset would call the rest safe to skip, which the helper rule forbids.
    assert selection.run_all


def test_a_suite_only_its_text_shows_still_runs_everything() -> None:
    """Every known test is selected, and texts are read on a best effort: not proof."""
    checkout = _checkout({"src/app.js": "x", "test/app.js": _CASES["test/app.js"]})
    selection = _select(checkout, _change("src/app.js"), {"src/app.js": ["test/app.js"]})
    assert selection.run_all
    assert selection.test_files == ("test/app.js",)


def test_a_changed_test_runs_though_the_map_measured_it_before() -> None:
    """A new case in it has no row yet, so the map cannot rule the file out."""
    case = _CASES["app/tests/cart_tests.py"]
    checkout = _checkout({"tests/cart_tests.py": case, "tests/test_b.py": ""})
    change = _change("tests/cart_tests.py")
    result = _result(checkout, change, {"tests/cart_tests.py": list(checkout.tracked)})
    result["measured_test_files"] = ["tests/cart_tests.py", "tests/test_b.py"]
    result["module_covered"] = {"tests/cart_tests.py": ["tests/test_b.py"]}
    assert set(_decide(checkout, change, result).test_files) == set(checkout.tracked)


def test_a_test_only_a_js_config_names_is_selected() -> None:
    texts = {
        "vitest.config.ts": 'export default { test: { include: ["src/**/*.ts"] } };',
        "src/cart.ts": "export const add = 1;\n",
        "src/cart.vitest.ts": 'it("adds", () => {});\n',
    }
    assert _checkout(texts).tests[0] == ["src/cart.vitest.ts"]


def test_a_test_only_a_package_script_names_is_selected() -> None:
    texts = {
        "package.json": '{"scripts": {"test": "xo && ava"}}',
        "index.js": "export const add = 1;\n",
        "test.js": 'test("adds", t => {});\n',
    }
    assert _checkout(texts).tests[0] == ["test.js"]


def test_an_always_run_test_stays_when_the_first_test_is_found_by_text() -> None:
    checkout = _checkout({"src/app.js": "x", "test/app.js": _CASES["test/app.js"]})
    change = _change("src/app.js")
    result = _result(checkout, change, {"src/app.js": ["test/app.js"]})
    result["always_run_tests"] = {"generic/walk.test": "it lists the source tree"}
    assert "generic/walk.test" in _decide(checkout, change, result).test_files


@pytest.mark.parametrize("shared", ["test/app.js", "test/data.js"])
def test_test_code_no_test_imports_still_runs_everything(shared: str) -> None:
    """A test its name does not show may also be a base others use without an import."""
    texts = _CASES | _HELPERS | {"src/app.js": "x"}
    route = _select(_checkout(texts), _change("src/app.js"), {"src/app.js": [shared]})
    assert route.run_all
    assert "imports that helper" in route.reasons[0]
    changed = _select(_checkout(texts), _change(shared), {shared: [shared]})
    assert changed.run_all
    assert (shared in changed.test_files) is (shared in _CASES)
