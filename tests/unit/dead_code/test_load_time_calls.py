"""An unused export initialized by a call is never deletion-ready."""

from __future__ import annotations

import pytest

from repowise.core.analysis.dead_code import load_time_calls
from repowise.core.analysis.dead_code.deletion_gate import apply_deletion_gate
from repowise.core.analysis.dead_code.load_time_calls import mark_load_time_calls
from repowise.core.analysis.dead_code.models import DeadCodeFindingData, DeadCodeKind
from tests.unit.dead_code._helpers import _build_graph


def _finding(path: str, name: str, line: int, kind: str = "constant") -> DeadCodeFindingData:
    return DeadCodeFindingData(
        kind=DeadCodeKind.UNUSED_EXPORT,
        file_path=path,
        symbol_name=name,
        symbol_kind=kind,
        confidence=1.0,
        reason="no importers",
        last_commit_at=None,
        commit_count_90d=0,
        lines=3,
        evidence=[],
        safe_to_delete=True,
        primary_owner=None,
        age_days=None,
        start_line=line,
        end_line=line + 2,
    )


def _marked(source: str, name: str, path: str = "src/actions.ts", kind: str = "constant") -> bool:
    lines = source.splitlines()
    line = next(i for i, text in enumerate(lines, 1) if name in text)
    (finding,) = mark_load_time_calls([_finding(path, name, line, kind)], {path: source.encode()})
    return finding.runs_at_load


@pytest.mark.parametrize(
    ("source", "name"),
    [
        ("export const actionZoom = register({\n  name: 'zoom',\n});\n", "actionZoom"),
        ("export const store = new Store<State>(initial);\n", "store"),
        ("export const t: Typed<(a: number) => void> = make<T>(x);\n", "t"),
        ("export const x = await load();\n", "x"),
        ("handler = router.add_route('/x', view)\n", "handler"),
        ("export const boot = (() => {\n  install();\n})();\n", "boot"),
        ("export const deep = (function () {\n  return f(g(h(1)));\n})();\n", "deep"),
        ("export const picked = (a || b).register({ id: 1 });\n", "picked"),
        ("export const bare = function () {\n  install();\n}();\n", "bare"),
        ("var setup = func() int {\n\treturn boot()\n}()\n", "setup"),
        ("export const m: Map<string, number>=new Map();\n", "m"),
        ("export const lazy = /* @__PURE__ */ createStore();\n", "lazy"),
        ("pub static CACHE: Lazy<Cache> = Lazy::new(Cache::default);\n", "CACHE"),
        ("export const m = registry?.add({ id: 1 });\n", "m"),
        ("export const box: Box<T = string> = make();\n", "box"),
    ],
)
def test_a_value_initialized_by_a_call_runs_at_load(source: str, name: str) -> None:
    assert _marked(source, name)


@pytest.mark.parametrize(
    ("source", "name"),
    [
        ("export const FORMATS = [1, 2, 3];\n", "FORMATS"),
        ("export const isEven = (n: number) => n % 2 === 0;\n", "isEven"),
        ("export const run = async (n) => n;\n", "run"),
        ("export const f = function (n) { return n; };\n", "f"),
        ("export const LIMIT = 10;\n", "LIMIT"),
        ("export const same = a == b;\n", "same"),
        ("export const typed = (a: number): number => a + 1;\n", "typed"),
        ("export const box: Box<T = string> = [];\n", "box"),
        ("export const TIMEOUT = (60 * 1000);\n", "TIMEOUT"),
        ("export const MASK = (1 << 20) - 1;\n", "MASK"),
        ("export const g = function (n) {\n  return f(n);\n};\n", "g"),
    ],
)
def test_a_literal_or_function_value_does_not(source: str, name: str) -> None:
    assert not _marked(source, name)


@pytest.mark.parametrize(
    ("path", "source", "name", "kind"),
    [
        ("a.ts", "export const hook = process.env.AUDIT && register('audit');\n", "hook", "constant"),
        ("a.ts", "export const hook = on ? register('a') : null;\n", "hook", "constant"),
        ("a.js", "export const hooks = [register('a')];\n", "hooks", "constant"),
        ("a.js", "export const hooks = {\n  ok: register('a'),\n};\n", "hooks", "constant"),
        ("a.py", "HOOK = DEBUG and register('a')\n", "HOOK", "constant"),
        ("a.ts", "export class Hook {\n  static {\n    register('a');\n  }\n}\n", "Hook", "class"),
        ("a.tsx", "export class Hook {\n  static done = register('a');\n}\n", "Hook", "class"),
        ("a.js", "export class Hook {\n  static done = register('a');\n}\n", "Hook", "class"),
        ("a.ts", "export class Hook {\n  [register('a')]() {}\n}\n", "Hook", "class"),
        ("a.ts", "export class Hook {\n  [register('a')] = 1;\n}\n", "Hook", "class"),
        ("a.ts", "export const api = {\n  [register('a')]() {},\n};\n", "api", "constant"),
        ("a.ts", "export enum Level {\n  High = register('a'),\n}\n", "Level", "enum"),
        ("a.py", "HOOK = {'a': lambda n=register('a'): n}\n", "HOOK", "constant"),
    ],
)
def test_a_call_deeper_in_the_declaration_runs_at_load(path, source, name, kind) -> None:
    assert _marked(source, name, path, kind)


@pytest.mark.parametrize(
    ("path", "source", "name", "kind"),
    [
        ("a.ts", "export const api = {\n  get: () => f(),\n  put() { f(); },\n};\n", "api", "constant"),
        ("a.ts", "export enum Level {\n  High = 1,\n}\n", "Level", "enum"),
        ("a.ts", "export const on = a && b;\n\n\nregister(1);\n", "on", "constant"),
        ("a.ts", "export class A {\n  x = f();\n  m() { f(); }\n}\n", "A", "class"),
        ("a.ts", "export class A {\n  static m() { f(); }\n  static n = 1;\n}\n", "A", "class"),
        ("a.py", "HANDLERS = {'a': lambda: f()}\n", "HANDLERS", "constant"),
        ("a.py", "class Row:\n    size = field()\n", "Row", "class"),
        ("h.go", "var handler = func(w int) int {\n\treturn w\n}\n", "handler", "variable"),
        ("A.java", "public class A { static { f(); } }\n", "A", "class"),
    ],
)
def test_a_call_that_waits_to_be_called_does_not(path, source, name, kind) -> None:
    assert not _marked(source, name, path, kind)


def test_a_finding_for_review_costs_no_parse(monkeypatch) -> None:
    monkeypatch.setattr(load_time_calls, "_parse", None)
    finding = _finding("a.ts", "hook", 1)
    finding.safe_to_delete = False
    mark_load_time_calls([finding], {"a.ts": b"export const hook = a && f();\n"})
    assert not finding.runs_at_load


def test_a_file_is_parsed_once_for_all_its_findings(monkeypatch) -> None:
    parsed = []
    real = load_time_calls._parse
    monkeypatch.setattr(
        load_time_calls, "_parse", lambda path, *rest: parsed.append(path) or real(path, *rest)
    )
    source = "export const a = 1;\n\n\nexport const b = on && f();\n"
    findings = [_finding("a.ts", "a", 1), _finding("a.ts", "b", 4)]

    mark_load_time_calls(findings, {"a.ts": source.encode()})

    assert [f.runs_at_load for f in findings] == [False, True]
    assert parsed == ["a.ts"]


def test_a_function_declaration_is_not_a_candidate() -> None:
    assert not _marked("export function register(x) { return x; }\n", "register", kind="function")


def test_the_gate_withholds_it_and_keeps_confidence() -> None:
    path = "src/actions.ts"
    source = b"export const actionZoom = register({\n  name: 'zoom',\n});\n"
    finding = _finding(path, "actionZoom", 1)
    mark_load_time_calls([finding], {path: source})
    graph = _build_graph({path: {"node_type": "file", "language": "typescript", "symbols": []}})
    apply_deletion_gate([finding], graph)
    assert not finding.safe_to_delete
    assert finding.confidence == 1.0
    assert any("calls something when the module loads" in line for line in finding.evidence)


def test_a_file_missing_from_the_source_map_is_read_from_disk(tmp_path) -> None:
    path = "src/actions.ts"
    (tmp_path / "src").mkdir()
    (tmp_path / path).write_text("export const actionZoom = register({ name: 'zoom' });\n")
    (finding,) = mark_load_time_calls([_finding(path, "actionZoom", 1)], {}, tmp_path)
    assert finding.runs_at_load


def test_a_source_that_cannot_be_read_is_not_proven_inert(tmp_path) -> None:
    (finding,) = mark_load_time_calls([_finding("src/gone.ts", "x", 1)], {}, tmp_path)
    assert finding.runs_at_load
