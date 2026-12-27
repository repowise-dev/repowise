"""A bare call whose name the calling function binds itself.

``function make(Class) { return new Class() }`` calls whatever class the
caller passes in, not the module's ``Class``: the parameter shadows every
same-named import and top-level declaration. The same holds for a local and
for a parameter of a function enclosing the caller, in TypeScript,
JavaScript and Python alike, and in Go, Swift and Dart. Kotlin resolves a call
past a binding it cannot invoke, so only a function-typed one shadows there.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

import pytest

from repowise.core.ingestion.call_resolver import CallResolver
from repowise.core.ingestion.languages.receiver_types import scan_call_shadows
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import parse_file


def _parse_all(
    tmp_path: Path, files: Mapping[str, str | bytes], language: str
) -> dict[str, ParsedFile]:
    out: dict[str, ParsedFile] = {}
    for rel, content in files.items():
        abs_ = tmp_path / rel
        abs_.parent.mkdir(parents=True, exist_ok=True)
        source = content if isinstance(content, bytes) else content.encode("utf-8")
        abs_.write_bytes(source)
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
        out[rel] = parse_file(info, source)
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


class TestGo:
    @pytest.mark.parametrize(
        "caller",
        [
            "func run() { add := func(int) {}; add(3) }",
            "func run() { var add = func(int) {}; add(3) }",
            "func run(add func(int)) { add(3) }",
            "var run = func(add func(int)) { add(3) }",
            "func run() (add func(int)) { add = func(int) {}; add(3); return }",
        ],
    )
    def test_local_hides_a_package_function(self, tmp_path: Path, caller: str) -> None:
        files = {"api.go": "package p\n" + caller, "util.go": "package p\nfunc add(int) {}\n"}
        assert _callees(tmp_path, files, "go", "run") == set()

    @pytest.mark.parametrize(
        ("declaration", "caller"),
        [
            ("func run() { type add int; _ = add(3) }", "run"),
            ("func run() { type add = int; _ = add(3) }", "run"),
            ("func run[add ~int]() { _ = add(3) }", "run"),
            (
                "type Box[T ~int] struct{}\nfunc (b Box[/* local */ add]) run() { _ = add(3) }",
                "Box::run",
            ),
        ],
    )
    def test_type_conversion_is_not_a_package_call(
        self, tmp_path: Path, declaration: str, caller: str
    ) -> None:
        files = {
            "api.go": "package p\n" + declaration + "\n",
            "util.go": "package p\nfunc add(i int) int { return i }\n",
        }
        assert _callees(tmp_path, files, "go", caller) == set()

    @pytest.mark.parametrize("header", ["func run()", "var run = func()"])
    def test_local_type_stops_at_the_end_of_its_block(self, tmp_path: Path, header: str) -> None:
        files = {
            "api.go": (
                f"package p\n{header} {{\n"
                "    { type add int; _ = add(3) }\n"
                "    add(4)\n}\n"
            ),
            "util.go": "package p\nfunc add(i int) int { return i }\n",
        }
        parsed = _parse_all(tmp_path, files, "go")
        resolver = CallResolver(parsed, {}, repo_path=str(tmp_path))
        hits = resolver.resolve_file("api.go", parsed["api.go"].calls)
        assert [(h.line, h.callee_id) for h in hits] == [(4, "util.go::add")]

    def test_sibling_literals_in_a_package_initializer_have_separate_scopes(
        self, tmp_path: Path
    ) -> None:
        files = {
            "api.go": (
                "package p\nvar runs = []func(func(int)){\n"
                "    func(f func(int)) { add(1) }, func(add func(int)) { add(2) },\n"
                "    func(add func(int)) { add(3) }, func(f func(int)) { add(4) },\n"
                "}\n"
            ),
            "util.go": "package p\nfunc add(int) {}\n",
        }
        parsed = _parse_all(tmp_path, files, "go")
        resolver = CallResolver(parsed, {}, repo_path=str(tmp_path))
        hits = resolver.resolve_file("api.go", parsed["api.go"].calls)
        assert [(h.line, h.callee_id) for h in hits] == [(3, "util.go::add"), (4, "util.go::add")]

    @pytest.mark.parametrize("path", ["calc/c.go", "helpers.go"])
    @pytest.mark.parametrize("local", ["", "add := func(int) {}; "])
    def test_bare_call_never_names_a_method(self, tmp_path: Path, path: str, local: str) -> None:
        package = "calc" if path.startswith("calc/") else "main"
        files = {
            "main.go": "package main\nfunc main() { " + local + "add(3) }\n",
            path: f"package {package}\ntype Acc struct{{}}\nfunc (*Acc) add(int) {{}}\n",
        }
        parsed = _parse_all(tmp_path, files, "go")
        resolver = CallResolver(parsed, {}, repo_path=str(tmp_path))
        assert resolver.resolve_file("main.go", parsed["main.go"].calls) == []

    def test_local_scope_excludes_initializer_and_ends_with_block(self, tmp_path: Path) -> None:
        files = {
            "main.go": (
                "package main\r\nfunc add() func() { return nil }\r\nfunc run() {\r\n"
                "    { add := add(); add() }\r\n"
                "    add()\r\n}\r\n"
            ),
        }
        parsed = _parse_all(tmp_path, files, "go")
        resolver = CallResolver(parsed, {}, repo_path=str(tmp_path))
        hits = resolver.resolve_file("main.go", parsed["main.go"].calls)
        assert [(h.line, h.callee_id) for h in hits] == [(4, "main.go::add"), (5, "main.go::add")]

    def test_invalid_bytes_in_a_comment_do_not_shift_local_scope(self, tmp_path: Path) -> None:
        source = (
            b"package p\nfunc add() {}\nfunc run() {\n"
            b"    // caf\xe9, d\xe9j\xe0 vu\n"
            b"    { add := func() {}; add() }\n"
            b"    add()\n}\n"
        )
        parsed = _parse_all(tmp_path, {"main.go": source}, "go")
        resolver = CallResolver(parsed, {}, repo_path=str(tmp_path))
        hits = resolver.resolve_file("main.go", parsed["main.go"].calls)
        assert [(h.line, h.callee_id) for h in hits] == [(6, "main.go::add")]

    def test_sibling_function_beats_same_file_method(self, tmp_path: Path) -> None:
        files = {
            "api.go": "package p\ntype Acc struct{}\nfunc (Acc) add() {}\nfunc run() { add() }\n",
            "util.go": "package p\nfunc add() {}\n",
        }
        assert _callees(tmp_path, files, "go", "run") == {"util.go::add"}

    def test_dot_import_names_a_function_not_a_method(self, tmp_path: Path) -> None:
        files = {
            "api.go": 'package p\nimport . "m/util"\nfunc run() { Add() }\n',
            "util/u.go": "package util\nfunc Add() {}\ntype Acc struct{}\nfunc (Acc) Add() {}\n",
        }
        assert _callees(tmp_path, files, "go", "run") == {"util/u.go::Add"}

    def test_parameter_of_a_function_type_is_not_a_local(self, tmp_path: Path) -> None:
        files = {
            "api.go": "package p\nfunc run(f func(add int)) { add() }\n",
            "util.go": "package p\nfunc add() {}\n",
        }
        assert _callees(tmp_path, files, "go", "run") == {"util.go::add"}

    def test_local_does_not_hide_a_selector(self, tmp_path: Path) -> None:
        files = {
            "api.go": "package p\nfunc run(a Acc, add func()) { a.add(); add() }\n",
            "util.go": "package p\ntype Acc struct{}\nfunc (Acc) add() {}\n",
        }
        assert _callees(tmp_path, files, "go", "run") == {"util.go::Acc::add"}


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

    def test_unshadowed_name_still_resolves(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "python", "plain") == {"util.py::helper"}

    def test_an_assignment_shadows_the_import(self, tmp_path: Path, files) -> None:
        assert _callees(tmp_path, files, "python", "rebinds") == set()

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
        # kotlinc resolves `onTopicClick("x")` past `onTopicClick: Int`, to a function in
        # scope and never to a member of a class it is not in.
        assert _callees(tmp_path, files, "kotlin", "plain") == set()
        files["util.kt"] += "fun onTopicClick(id: String) {}\n"
        assert _callees(tmp_path, files, "kotlin", "plain") == {"util.kt::onTopicClick"}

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
