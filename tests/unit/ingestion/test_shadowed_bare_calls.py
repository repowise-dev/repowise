"""A bare call whose name the calling function binds itself.

``function make(Class) { return new Class() }`` calls whatever class the
caller passes in, not the module's ``Class``: the parameter shadows every
same-named import and top-level declaration. The same holds for a local and
for a parameter of a function enclosing the caller, in TypeScript,
JavaScript and Python alike, and in Swift and Dart. Kotlin resolves a call
past a binding it cannot invoke, so only a function-typed one shadows there.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.languages.receiver_types import scan_bindings, scan_call_shadows
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import parse_file


def _parse_all(tmp_path: Path, files: dict[str, str], language: str) -> dict[str, ParsedFile]:
    out: dict[str, ParsedFile] = {}
    for rel, content in files.items():
        abs_ = tmp_path / rel
        abs_.parent.mkdir(parents=True, exist_ok=True)
        abs_.write_text(content, encoding="utf-8")
        info = FileInfo(
            path=rel,
            abs_path=str(abs_),
            language=language,
            size_bytes=abs_.stat().st_size,
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=False,
        )
        out[rel] = parse_file(info, content.encode("utf-8"))
    return out


def _callees(tmp_path: Path, files: dict[str, str], language: str, caller: str) -> set[str]:
    """Every callee of *caller* in ``api.*``, which imports ``util.*``."""
    parsed = _parse_all(tmp_path, files, language)
    api, util = sorted(parsed, key=lambda rel: not rel.startswith("api"))
    for imp in parsed[api].imports:
        imp.resolved_file = util
        for binding in imp.bindings:
            binding.source_file = util
    resolver = CallResolver(parsed, {api: {util}}, repo_path=str(tmp_path))
    return {
        rc.callee_id
        for rc in resolver.resolve_file(api, parsed[api].calls)
        if rc.caller_id == f"{api}::{caller}"
    }


TS_UTIL = """\
export abstract class Class {}
export function helper(x: number): number {
  return x + 1;
}
"""

TS_API = """\
import * as util from "./util";
import { Class, helper } from "./util";

export function _union(
  Class: util.SchemaClass<util.Class>,
  options: unknown,
) {
  return new Class(options);
}

export function withLocal(n: number) {
  const helper = (v: number) => v * 2;
  return helper(n);
}

export function plain(n: number) {
  return new Class(helper(n));
}

export function typed(a: Class, b = helper) {
  return helper(a, b);
}

export function laterCallback(xs: number[]) {
  const y = helper(1);
  return xs.map((helper) => helper + y);
}
"""


class TestTypeScript:
    @pytest.fixture
    def files(self) -> dict[str, str]:
        return {"util.ts": TS_UTIL, "api.ts": TS_API}

    def test_parameter_shadows_the_imported_class(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "typescript", "_union") == set()

    def test_local_shadows_the_imported_function(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "typescript", "withLocal") == set()

    def test_unshadowed_names_still_resolve(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "typescript", "plain") == {
            "util.ts::Class",
            "util.ts::helper",
        }

    def test_annotation_and_default_bind_nothing(self, tmp_path: Path, files) -> None:
        # `Class` is only a type and `helper` only a default here.
        assert _callees(tmp_path, files, "typescript", "typed") == {"util.ts::helper"}

    def test_a_later_callback_parameter_does_not_shadow(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "typescript", "laterCallback") == {"util.ts::helper"}


JS_UTIL = """\
export function helper(x) {
  return x + 1;
}
"""

JS_API = """\
import { helper } from "./util.js";

export function shadowed(helper, n) {
  return helper(n);
}

export function plain(n) {
  return helper(n);
}

export function hoisted(n) {
  const r = helper(n);
  return r;

  function helper(v) {
    return v;
  }
}

export function outer() {
  return helper(1);
  function later() {
    function helper() {}
  }
}
"""


class TestJavaScript:
    @pytest.fixture
    def files(self) -> dict[str, str]:
        return {"util.js": JS_UTIL, "api.js": JS_API}

    def test_parameter_shadows_the_import(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "javascript", "shadowed") == set()

    def test_unshadowed_name_still_resolves(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "javascript", "plain") == {"util.js::helper"}

    def test_a_later_function_declaration_is_hoisted(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "javascript", "hoisted") == set()

    def test_a_declaration_hoists_only_into_its_own_function(self, tmp_path: Path, files) -> None:
        # `helper` is declared inside `later`, so `outer` still calls the import.
        assert _callees(tmp_path, files, "javascript", "outer") == {"util.js::helper"}


PY_UTIL = """\
def helper(x):
    return x + 1
"""

PY_API = """\
from util import helper


def shadowed(helper, n):
    return helper(n)


def plain(n, fallback: int = 0):
    return helper(n)


def rebinds(n):
    helper = len
    return helper(n)


def declares_global(n):
    global helper
    helper = helper or len
    return helper(n)


def encloses(n):
    helper = len

    def inner():
        nonlocal helper
        return helper(n)

    return inner
"""


class TestPython:
    @pytest.fixture
    def files(self) -> dict[str, str]:
        return {"util.py": PY_UTIL, "api.py": PY_API}

    def test_parameter_shadows_the_import(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "python", "shadowed") == set()

    @pytest.mark.xfail(strict=True, reason="a module name whose new value reads itself is unknown")
    def test_unshadowed_name_still_resolves(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "python", "plain") == {"util.py::helper"}

    def test_an_assignment_shadows_the_import(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "python", "rebinds") == set()

    @pytest.mark.xfail(strict=True, reason="a module name whose new value reads itself is unknown")
    def test_a_global_name_is_the_modules(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "python", "declares_global") == {"util.py::helper"}

    def test_a_nonlocal_name_stays_the_enclosing_functions(self, tmp_path: Path, files) -> None:
        # Nothing module-level is the callee, whichever caller the site is filed under.
        parsed_callees = _callees(tmp_path, files, "python", "encloses") | _callees(
            tmp_path, files, "python", "encloses::inner"
        )
        assert "util.py::helper" not in parsed_callees


KT_UTIL = """package app

class TopicsViewModel {
    fun onTopicClick(id: String) {}
}
"""

KT_API = """package app

@Composable
fun TopicCard(
    name: String,
    onTopicClick: (String) -> Unit,
) {
    onTopicClick(name)
}

fun plain(onTopicClick: Int) {
    onTopicClick("x")
}

fun member(onTopicClick: (String) -> Unit, vm: TopicsViewModel) {
    vm.onTopicClick("x")
}
"""

SWIFT_UTIL = """func helper(_ x: Int) -> Int {
    return x + 1
}
"""

SWIFT_API = """func shadowed(with helper: (Int) -> Int) -> Int {
    return helper(1)
}

func plain(_ n: Int) -> Int {
    return helper(n)
}
"""

DART_UTIL = """int helper(int x) => x + 1;
"""

DART_API = """import 'util.dart';

int shadowed(int Function(int) helper) {
  return helper(1);
}

int plain(int n, {int Function(int)? other}) {
  return helper(n);
}
"""


class TestKotlin:
    @pytest.fixture
    def files(self) -> dict[str, str]:
        return {"util.kt": KT_UTIL, "api.kt": KT_API}

    def test_a_function_typed_parameter_shadows(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "kotlin", "TopicCard") == set()

    def test_a_parameter_it_cannot_invoke_does_not(self, tmp_path: Path, files) -> None:
        # kotlinc resolves `onTopicClick("x")` past `onTopicClick: Int`.
        assert _callees(tmp_path, files, "kotlin", "plain") == {
            "util.kt::TopicsViewModel::onTopicClick"
        }

    def test_a_member_call_is_never_the_parameter(self, tmp_path: Path, files) -> None:
        assert "util.kt::TopicsViewModel::onTopicClick" in _callees(
            tmp_path, files, "kotlin", "member"
        )


class TestSwiftAndDart:
    @pytest.mark.parametrize(
        ("language", "files"),
        [
            ("swift", {"util.swift": SWIFT_UTIL, "api.swift": SWIFT_API}),
            ("dart", {"util.dart": DART_UTIL, "api.dart": DART_API}),
        ],
    )
    def test_a_parameter_shadows(self, tmp_path: Path, language: str, files) -> None:
        util = next(rel for rel in files if rel.startswith("util"))
        assert _callees(tmp_path, files, language, "shadowed") == set()
        assert _callees(tmp_path, files, language, "plain") == {f"{util}::helper"}


class TestBindingScan:
    def test_typescript_parameter_types_and_defaults_are_not_bindings(self) -> None:
        names = {n for _, n in scan_bindings("function f(a: Foo<K, V>, b = make) {}", "typescript")}
        assert names == {"f", "a", "b"}

    def test_an_arrow_return_type_is_not_a_binding(self) -> None:
        text = "const create = (params?: P): ZodString => new ZodString(params);"
        names = {n for _, n in scan_bindings(text, "typescript")}
        assert "ZodString" not in names
        assert {"create", "params"} <= names

    def test_a_function_type_parameter_is_not_a_binding(self) -> None:
        text = "const f = (c: C, cb: (stream: S) => void): R => {\n  return stream(c, cb)\n}"
        assert "stream" not in {n for _, n in scan_bindings(text, "typescript")}

    def test_a_destructuring_pattern_ends_at_its_own_bracket(self) -> None:
        text = "for (const [k, v] of xs) {\n  out.push(serialize(k, v))\n}\nh['x'] = 1\n"
        bound = scan_bindings(text, "typescript")
        assert "serialize" not in {n for _, n in bound}
        assert {(1, "k"), (1, "v")} <= set(bound)

    def test_destructured_parameters_are_bindings(self) -> None:
        text = "function f({ a, b: c }: Props, [d]: T[]) {}"
        names = {n for _, n in scan_bindings(text, "typescript")}
        assert {"a", "b", "c", "d"} <= names
        assert "Props" not in names

    def test_python_annotations_and_defaults_are_not_bindings(self) -> None:
        names = {n for _, n in scan_bindings("def f(a: int, b=make):\n    pass\n", "python")}
        assert names == {"a", "b"}

    def test_javascript_reads_with_the_typescript_shapes(self) -> None:
        names = {n for _, n in scan_bindings("const f = (x, y) => x;", "javascript")}
        assert {"f", "x", "y"} <= names

    def test_kotlin_shadows_only_with_invokable_bindings(self) -> None:
        text = (
            "fun f(a: (Int) -> Unit, b: Int, c: @Composable () -> Unit,\n"
            "      d: suspend Call.() -> T, e: ((Int) -> Unit)? = null) {\n"
            "    val g = { 1 }\n    val h = 2\n}\n"
        )
        names = {n for _, n in scan_call_shadows(text, "kotlin")}
        assert names == {"a", "c", "d", "e", "g"}

    def test_swift_parameters_bind_their_inner_names(self) -> None:
        text = "func f(_ a: Int, with b: @escaping () -> Void) {}\ninit(c: Int) {}\nfoo(d: 1)\n"
        assert {n for _, n in scan_call_shadows(text, "swift")} == {"a", "b", "c"}

    def test_dart_parameters_bind_unless_they_initialize_a_field(self) -> None:
        text = (
            "void f(int a, {required void Function() b, this.c, int d = 3}) {}\n"
            "W({super.key, this.e});\ng(h);\n"
        )
        assert {n for _, n in scan_call_shadows(text, "dart")} == {"a", "b", "d"}

    def test_dart_names_closing_an_optional_group_bind(self) -> None:
        text = (
            "void f({required void Function() a}) {}\n"
            "void g({Function()? b}) {}\nvoid h([VoidCallback c]) {}\n"
        )
        assert {n for _, n in scan_call_shadows(text, "dart")} == {"a", "b", "c"}


class TestJsxAttributes:
    """An attribute written on a line of its own is no assignment, so it hides no imported name."""

    def test_an_attribute_on_its_own_line_binds_nothing_and_an_assignment_beside_it_binds(
        self,
    ) -> None:
        text = (
            "let a, b, c, d;\n"
            'function Page() {\n  return (\n    <T\n      cols={cols}\n      label="x"\n'
            "      t={`a`}\n    />\n  );\n}\n"
            "a = {};\nb += 1;\nc ??= 2;\nd= 3;\n"
        )
        assert {n for _, n in scan_bindings(text, "typescript")} == {"Page", "a", "b", "c", "d"}

    @pytest.mark.parametrize(
        ("suffix", "statement", "callees"),
        [
            pytest.param(
                ".tsx",
                "return (\n    <Table\n      helper={helper}\n    />\n  ) && helper(n);",
                {"util.tsx::helper"},
                id="attribute-on-its-own-line",
            ),
            pytest.param(
                ".tsx", "helper={};\n  return helper(n);", {"util.tsx::helper"}, id="tsx-no-spaces"
            ),
            pytest.param(
                ".ts",
                "return (\n    <Table\n      helper={helper}\n    />\n  ) && helper(n);",
                {"util.ts::helper"},
                id="ts-holding-jsx",
            ),
            pytest.param(
                ".ts",
                "const t = '<b>a</b>';\n  helper={};\n  return helper(n);",
                set(),
                id="ts-jsx-token-in-string",
            ),
        ],
    )
    def test_a_line_of_the_shape_of_an_attribute_hides_an_import_only_where_it_assigns(
        self, tmp_path: Path, suffix: str, statement: str, callees: set[str]
    ) -> None:
        files = {
            f"util{suffix}": "export function helper(x: number) { return x; }\n",
            f"api{suffix}": (
                'import { helper } from "./util";\n'
                f"export function run(n) {{\n  {statement}\n}}\n"
            ),
        }
        assert _callees(tmp_path, files, "typescript", "run") == callees
