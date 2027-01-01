"""Extract Method models ``await``: an awaiting span becomes an async helper.

A span lifted out of an async function that awaits inside it only works as a
helper declared async whose call site is awaited. The slicer marks such spans
``needs_async`` from the language's ``await_kinds`` during its one metrics
pass; the plan carries the flag, and a span whose enclosing function is not
async (a C++ coroutine) is a judgment call rather than a mechanical step.
"""

from __future__ import annotations

import textwrap
from dataclasses import dataclass

import pytest

from repowise.core.analysis.health.complexity.languages import get_language_map
from repowise.core.analysis.health.dataflow import (
    analyze_file,
    find_extractions,
)
from repowise.core.analysis.health.dataflow.dialects.csharp import (
    awaits_context_free,
    tied_locals,
)
from repowise.core.analysis.health.refactoring.extract_method import (
    ExtractMethodDetector,
    host_is_async,
)
from repowise.core.analysis.health.refactoring.models import (
    RefactoringContext,
    RefactoringSuggestion,
)
from repowise.core.analysis.health.refactoring.preconditions import classify_step


@dataclass
class _Finding:
    biomarker_type: str
    function_name: str
    line_start: int
    health_impact: float


def _functions(language: str, ext: str, src: str):
    from repowise.core.ingestion.parser import _get_language

    if _get_language(language) is None:
        pytest.skip(f"tree-sitter language pack missing for {language}")
    res = analyze_file(f"m.{ext}", language, textwrap.dedent(src).encode(), flagged_only=False)
    if res.stats.functions_seen == 0:
        pytest.skip(f"tree-sitter language pack missing for {language}")
    return res.functions


def _flags(language: str, ext: str, src: str) -> dict[tuple[int, int], bool]:
    """``needs_async`` per candidate span of the file's first function."""
    fn = _functions(language, ext, src)[0]
    return {
        (x.start_line, x.end_line): x.needs_async
        for x in find_extractions(fn, get_language_map(language))
    }


def _plans(language: str, ext: str, src: str):
    fns = _functions(language, ext, src)
    ctx = RefactoringContext(
        file_path=f"m.{ext}",
        language=language,
        nloc=100,
        findings=[_Finding("complex_method", f.name, f.start_line, 1.5) for f in fns],
        function_analyses=fns,
    )
    return ExtractMethodDetector().detect(ctx)


# The two halves of one async function: lines 3-10 await, lines 11-18 do not.
_PY = """
async def load(session, rows, limit):
    total = 0
    for r in rows:
        if r.kind == "a":
            total += await session.count(r)
        elif r.kind == "b":
            total -= 1
        else:
            total += 2
    seen = 0
    for r in rows:
        if r.size > limit:
            seen += 1
        elif r.size < 0:
            seen -= 1
        else:
            seen += 2
    return total + seen
"""


def _spans_within(flags: dict[tuple[int, int], bool], lo: int, hi: int) -> set[bool]:
    return {flag for (s, e), flag in flags.items() if lo <= s and e <= hi}


def test_python_awaiting_span_needs_async_and_a_plain_one_does_not():
    flags = _flags("python", "py", _PY)
    assert _spans_within(flags, 3, 10) == {True}
    assert _spans_within(flags, 11, 18) == {False}


@pytest.mark.parametrize(
    "replacement",
    [
        "async with session.begin():\n                total += 1",
        "async for x in session.stream(r):\n                total += x",
    ],
)
def test_python_async_with_and_async_for_need_async(replacement: str):
    src = _PY.replace("total += await session.count(r)", replacement)
    flags = _flags("python", "py", src)
    assert _spans_within(flags, 3, 11) == {True}
    assert _spans_within(flags, 12, 19) == {False}


_TS = """
async function load(session: S, rows: R[], limit: number): Promise<number> {
  let total = 0;
  for (const r of rows) {
    if (r.kind === "a") {
      total += await session.count(r);
    } else {
      total -= 1;
    }
  }
  let seen = 0;
  for (const r of rows) {
    if (r.size > limit) {
      seen += 1;
    } else {
      seen -= 1;
    }
  }
  return total + seen;
}
"""


def test_typescript_await_marks_only_the_awaiting_span():
    flags = _flags("typescript", "ts", _TS)
    assert _spans_within(flags, 3, 10) == {True}
    assert _spans_within(flags, 11, 18) == {False}


def test_typescript_for_await_needs_async():
    src = _TS.replace(
        "  for (const r of rows) {\n    if (r.kind",
        "  for await (const r of session.stream()) {\n    if (r.kind",
    ).replace("total += await session.count(r);", "total += r.n;")
    assert "for await" in src
    flags = _flags("typescript", "ts", src)
    assert _spans_within(flags, 3, 10) == {True}


def test_typescript_await_inside_an_async_arrow_does_not_count():
    src = _TS.replace(
        "total += await session.count(r);",
        "total += 1;\n      const later = async () => { await session.flush(); };",
    )
    assert set(_flags("typescript", "ts", src).values()) == {False}


_RUST = """
async fn load(session: &S, rows: &[R], limit: i64) -> i64 {
    let mut total = 0;
    for r in rows {
        if r.kind == 1 {
            total += session.count(r).await;
        } else {
            total -= 1;
        }
    }
    let mut seen = 0;
    for r in rows {
        if r.size > limit {
            seen += 1;
        } else {
            seen -= 1;
        }
    }
    total + seen
}
"""


def test_rust_dot_await_marks_only_the_awaiting_span():
    flags = _flags("rust", "rs", _RUST)
    assert _spans_within(flags, 3, 10) == {True}
    assert _spans_within(flags, 11, 18) == {False}


# The shape of ``attention.py::_health_items``: an async function whose second
# half aggregates rows read by awaiting ``session.execute`` inside a loop header.
_HEALTH_ITEMS = """
async def _health_items(session, repo_id, scoped, paths):
    rows = (await session.execute(select_rows(scoped))).all()
    total = await session.scalar(count_rows(scoped)) or 0
    if not rows:
        return [], int(total), ""

    lead_biomarker = {}
    history_lead = {}
    for path, biomarker in (
        await session.execute(select_leads(scoped, paths))
    ).all():
        if category(biomarker) == HISTORY:
            history_lead.setdefault(path, biomarker)
        else:
            lead_biomarker.setdefault(path, biomarker)
    for path, biomarker in history_lead.items():
        lead_biomarker.setdefault(path, biomarker)

    items = [
        {
            "id": f"health-{row.file_path}",
            "severity": severity(max(1.0, 10.0 - float(row.impact or 0.0))),
            "subtype": lead_biomarker.get(row.file_path),
            "weight": float(row.impact or 0.0),
        }
        for row in rows
    ]
    return items, int(total), ""
"""


def test_health_items_plan_is_an_async_helper_and_stays_mechanical():
    plans = _plans("python", "py", _HEALTH_ITEMS)
    assert plans, "the _health_items shape should still be offered a plan"
    plan = plans[0]
    assert plan.plan["needs_async"] is True
    assert plan.plan["async_host"] is True
    assert "async_helper_unexpressible" not in classify_step(plan).reasons


_CPP = """
task<int> load(S& session, std::vector<R>& rows, int limit) {
    int total = 0;
    for (auto& r : rows) {
        if (r.kind == 1) {
            total += co_await session.count(r);
        } else {
            total -= 1;
        }
    }
    int seen = 0;
    for (auto& r : rows) {
        if (r.size > limit) {
            seen += 1;
        } else {
            seen -= 1;
        }
    }
    co_return total + seen;
}
"""


def test_cpp_co_await_needs_async_in_a_host_that_cannot_say_so():
    fn = _functions("cpp", "cpp", _CPP)[0]
    lmap = get_language_map("cpp")
    flags = {(x.start_line, x.end_line): x.needs_async for x in find_extractions(fn, lmap)}
    assert _spans_within(flags, 3, 10) == {True}
    assert _spans_within(flags, 11, 18) == {False}
    assert host_is_async(fn.fn_node, lmap, "cpp") is False


@pytest.mark.parametrize(
    ("language", "ext", "src", "expected"),
    [
        ("python", "py", "async def f():\n    pass\n", True),
        ("python", "py", "def f():\n    pass\n", False),
        ("python", "py", "@retry(3)\nasync def f():\n    pass\n", True),
        ("python", "py", "class C:\n    async def f(self):\n        pass\n", True),
        ("python", "py", "class C:\n    def f(self):\n        pass\n", False),
        ("typescript", "ts", "async function f() { return 1; }", True),
        ("typescript", "ts", "function f() { return 1; }", False),
        ("typescript", "ts", "class C { async f() { return 1; } }", True),
        ("typescript", "ts", "class C { f() { return 1; } }", False),
        ("rust", "rs", "async fn f() -> i32 { 1 }", True),
        ("rust", "rs", "fn f() -> i32 { let b = async { 1 }; 1 }", False),
        ("rust", "rs", "impl S { pub async unsafe fn f(&self) -> i32 { 1 } }", True),
        ("rust", "rs", "impl S { pub unsafe fn f(&self) -> i32 { 1 } }", False),
    ],
)
def test_host_is_async_reads_the_declaration_not_the_body(language, ext, src, expected):
    fn = _functions(language, ext, src)[0]
    assert host_is_async(fn.fn_node, get_language_map(language), language) is expected


@pytest.mark.parametrize("host", ["async fn load", "fn load"])
def test_rust_await_inside_an_async_block_does_not_suspend_the_host(host: str):
    src = _RUST.replace(
        "total += session.count(r).await;",
        "total += 1;\n            let f = async { session.flush().await };",
    ).replace("async fn load", host)
    assert set(_flags("rust", "rs", src).values()) == {False}


def test_cpp_spans_holding_co_yield_or_co_return_are_refused():
    src = _CPP.replace("total -= 1;", "co_yield total;")
    fn = _functions("cpp", "cpp", src)[0]
    spans = [(x.start_line, x.end_line) for x in find_extractions(fn, get_language_map("cpp"))]
    assert spans, "the plain half should still be offered"
    assert not any(s <= 8 <= e for s, e in spans)  # co_yield
    assert not any(s <= 19 <= e for s, e in spans)  # co_return


def _step(plan: dict) -> RefactoringSuggestion:
    return RefactoringSuggestion(
        refactoring_type="extract_method",
        file_path="m.cpp",
        target_symbol="load",
        line_start=1,
        line_end=12,
        plan=plan,
        evidence={"slice_nloc": 8, "ccn_removed": 2},
        impact_delta=0.5,
        effort_bucket="S",
        blast_radius={"scope": "local"},
        confidence="high",
        source_biomarker="complex_method",
    )


def test_an_awaiting_span_with_no_async_host_is_a_judgment_call():
    base = {"span": {"start": 3, "end": 9}, "params": [], "returns": []}
    blocked = classify_step(_step({**base, "needs_async": True, "async_host": False}))
    assert blocked.classification == "judgment"
    assert blocked.reasons == ("async_helper_unexpressible",)
    for plan in (
        {**base, "needs_async": True, "async_host": True},
        {**base, "needs_async": False},
        base,  # stored before the field existed
    ):
        assert classify_step(_step(plan)).classification == "mechanical"


_CSHARP = """
public class C {
    public async Task<int> Load(S session, List<R> rows, int limit)
    {
        var total = 0;
        foreach (var r in rows)
        {
            if (r.Kind == 1)
            {
                total += await session.CountAsync(r).ConfigureAwait(false);
            }
            else
            {
                total -= 1;
            }
        }
        var seen = 0;
        foreach (var r in rows)
        {
            if (r.Size > limit)
            {
                seen += 1;
            }
            else
            {
                seen -= 1;
            }
        }
        return total + seen;
    }
}
"""
_CS_AWAIT = "total += await session.CountAsync(r).ConfigureAwait(false);"


def test_csharp_await_marks_only_the_awaiting_span():
    flags = _flags("csharp", "cs", _CSHARP)
    assert _spans_within(flags, 5, 16) == {True}
    assert _spans_within(flags, 17, 28) == {False}


@pytest.mark.parametrize(
    "replacement",
    [
        "await foreach (var x in session.StreamAsync(r)) { total += x; }",
        "await using var tx = session.Begin(r);\n                total += 1;",
    ],
)
def test_csharp_await_foreach_and_await_using_need_async(replacement: str):
    flags = _flags("csharp", "cs", _CSHARP.replace(_CS_AWAIT, replacement))
    assert True in _spans_within(flags, 5, 17)


@pytest.mark.parametrize(
    "replacement",
    [
        "total += 1;\n                Func<Task> later = async () => await session.FlushAsync();",
        "total += 1;\n                Func<Task> later = async delegate { await session.FlushAsync(); };",
        "total += 1;\n                async Task Later() { await session.FlushAsync(); }",
    ],
)
def test_csharp_await_inside_a_lambda_delegate_or_local_function_does_not_count(
    replacement: str,
):
    flags = _flags("csharp", "cs", _CSHARP.replace(_CS_AWAIT, replacement))
    assert True not in set(flags.values())


@pytest.mark.parametrize(
    ("src", "expected"),
    [
        ("class C { async Task F() { await G(); } }", True),
        ("class C { async ValueTask<int> F() { return await G(); } }", True),
        ("class C { Task F() { return G(); } }", False),
    ],
)
def test_csharp_host_is_async_reads_the_modifier(src: str, expected: bool):
    fn = _functions("csharp", "cs", src)[0]
    assert host_is_async(fn.fn_node, get_language_map("csharp"), "csharp") is expected


def test_csharp_awaiting_plan_names_the_task_return_type():
    plans = [p for p in _plans("csharp", "cs", _CSHARP) if p.plan.get("needs_async")]
    assert plans, "the awaiting half should be offered"
    plan = plans[0].plan
    assert plan["async_host"] is True
    assert plan["new_symbol"]["async"] is True
    notes = plan["new_symbol"].get("notes") or []
    expected = "`async Task<T>`" if plan["returns"] else "`async Task`"
    assert any(expected in n and "await its call" in n for n in notes)
    assert "async_helper_unexpressible" not in classify_step(plans[0]).reasons
    assert any("await its call with `.ConfigureAwait(false)`" in n for n in notes)


@pytest.mark.parametrize(
    "replacement",
    [
        "total += await session.CountAsync(r);",
        # One await returns to the caller's context, so the call does too.
        "total += await session.CountAsync(r).ConfigureAwait(false);\n"
        "                await session.FlushAsync();",
    ],
)
def test_csharp_call_is_plainly_awaited_when_an_await_keeps_the_context(replacement: str):
    plans = _plans("csharp", "cs", _CSHARP.replace(_CS_AWAIT, replacement))
    notes = [n for p in plans if p.plan["needs_async"] for n in p.plan["new_symbol"]["notes"]]
    assert notes and not any("ConfigureAwait" in n for n in notes)


@pytest.mark.parametrize(
    ("replacement", "expected"),
    [
        ("await foreach (var x in session.S(r).ConfigureAwait(false)) { total += x; }", True),
        ("await foreach (var x in session.S(r)) { total += x.ConfigureAwait(false); }", False),
        (
            "await using (session.S(r).ConfigureAwait(continueOnCapturedContext: false)) { total += 1; }",
            True,
        ),
        ("await using var t = session.S(r).ConfigureAwait(false);", True),
        ("Func<Task> f = async () => await session.S(r);", False),
        ("await session.S(r).ConfigureAwait(true);", False),
        # The outer await, and the disposal, keep the context.
        ("await session.S(await session.T(r).ConfigureAwait(false));", False),
        ("await using var t = await session.S(r).ConfigureAwait(false);", False),
    ],
)
def test_csharp_awaits_context_free(replacement: str, expected: bool):
    fn = _functions("csharp", "cs", _CSHARP.replace(_CS_AWAIT, replacement))[0]
    assert awaits_context_free(fn.fn_node, 5, 17) is expected


def _csharp_refusals(src: str) -> tuple[list[RefactoringSuggestion], set[str]]:
    """The C# plans of *src*, and why its spans were refused."""
    fn = _functions("csharp", "cs", src)[0]
    finding = _Finding("complex_method", fn.name, fn.start_line, 1.5)
    finding.details = {}
    ctx = RefactoringContext(
        file_path="m.cs", language="csharp", nloc=100, findings=[finding], function_analyses=[fn]
    )
    plans = ExtractMethodDetector().detect(ctx)
    return plans, set(finding.details.get("extract_method_stage_refused", ()))


@pytest.mark.parametrize(
    "declaration",
    ["ReadOnlySpan<int> data = Get();", "System.Span <int> data = Get();"],
)
def test_csharp_awaiting_span_never_passes_a_stack_only_value(declaration: str):
    src = _CSHARP.replace("var total = 0;", f"{declaration}\n        var total = 0;", 1)
    src = src.replace("total -= 1;", "total -= data[0];").replace("seen -= 1;", "seen -= data[1];")
    plans, refused = _csharp_refusals(src)
    assert "async_stack_only" in refused
    assert not any(p.plan["needs_async"] and "data" in p.plan["params"] for p in plans)


_CS_BY_REF = _CSHARP.replace("async Task<int>", "int").replace(_CS_AWAIT, "total += r.Size;")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("int limit)", "int limit, ref int hits)"),
        ("int limit)", "int limit, out int hits)"),
        # A struct changed by its own method: no write the def/use pass sees.
        ("int limit)", "int limit, ref Reader hits)"),
    ],
)
def test_csharp_span_using_a_ref_it_does_not_return_is_refused(old: str, new: str):
    use = "hits.Read();" if "Reader" in new else "hits = 1;"
    src = _CS_BY_REF.replace(old, new).replace("total -= 1;", use).replace("seen -= 1;", use)
    plans, refused = _csharp_refusals(src)
    assert "by_ref_lost" in refused
    assert plans == []


def test_csharp_tied_locals_by_declaration():
    src = """
    class C { void F(ref int a, out int b, in int c, int d, scoped Span<int> e) {
        ref int f = ref a;
        foreach (ref var g in e) { }
        foreach (var h in e) { }
        bool Local(out int d, Span<int> i) { d = 1; return true; }
    } }
    """
    tied = tied_locals(_functions("csharp", "cs", src)[0].fn_node)
    assert tied.by_ref == {"a", "b", "f", "g"}
    assert tied.stack_only == {"e"}


def _cs_locals(before: str, use: str, after: str) -> str:
    """``_CS_BY_REF`` with *before* ahead of its loops, *use* in both and *after* last."""
    src = _CS_BY_REF.replace("var total = 0;", f"{before}\n        var total = 0;")
    src = src.replace("return total + seen;", f"return total + seen;\n        {after}")
    return src.replace("total -= 1;", use).replace("seen -= 1;", use)


@pytest.mark.parametrize(
    ("before", "use", "after", "reason"),
    [
        ("", "Add(r);", "void Add(R r) { Log(r); }", "local_function"),
        ("", "rows.ForEach(Add);", "void Add(R r) { Log(r); }", "local_function"),
        ("void Add(R r, int n = 1) { Log(r); }", "Add(r);", "", "local_function"),
        ("var q = new { A = 1 };", "Log(q.A);", "", "anonymous_type"),
        ("var q = rows.Select(r => new { r.Size }).ToList();", "Log(q.Count);", "", "anonymous_type"),
    ],
)
def test_csharp_helper_out_of_reach_is_refused(before: str, use: str, after: str, reason: str):
    """The same lines are offered without the use, so the refusal is its doing."""
    plans, refused = _csharp_refusals(_cs_locals(before, "Log(1);", after))
    assert plans and reason not in refused
    plans, refused = _csharp_refusals(_cs_locals(before, use, after))
    assert plans == [] and reason in refused


def test_csharp_anonymous_local_refuses_only_in_its_own_block():
    """A sibling block's variable of the same name is another one."""
    before = "if (rows.Count > 9) { var q = new { A = 1 }; Log(q.A); }\n if (ready) { var q = 1;"
    src = _cs_locals(before, "Log(q);", "}\n return 0;")
    plans, refused = _csharp_refusals(src)
    assert "anonymous_type" not in refused
    assert ["q" in p.plan["params"] for p in plans] == [True]

    _, refused = _csharp_refusals(src.replace("var q = 1;", "var q = new { B = 1 };"))
    assert "anonymous_type" in refused


def test_csharp_anonymous_local_is_read_in_its_own_block():
    src = """
    class C { void F(bool ok, int kind) {
        if (ok) { var q = new { A = 1 }; } else { var q = 1; var copy = q; }
        switch (kind) { case 1: var s = new { A = 1 }; break; default: s = null; var t = s; break; }
    } }
    """
    tied = tied_locals(_functions("csharp", "cs", src)[0].fn_node)
    assert [a.name for a in tied.anonymous] == ["q", "s", "t"]


def test_csharp_local_function_taken_as_a_delegate_is_offered():
    plans, refused = _csharp_refusals(_cs_locals("void Add(R r) { Log(r); }", "Add(r);", ""))
    assert "local_function" not in refused
    assert ["Add" in p.plan["params"] for p in plans] == [True]


def test_csharp_anonymous_locals():
    src = """
    class C { async Task F(IQueryable<Row> rows, Dictionary<int, Row> byId) {
        var one = new { A = 1 };
        var items = new[] { new { A = 1 } };
        var query = from r in rows join o in byId on r.Id equals o.Key where r.Ok select new { r, o };
        var groups = from x in query group x by x.r.Id into g select g;
        var found = (await query.Where(x => x.r.Ok).ToListAsync())?.FirstOrDefault();
        var lookup = query.ToDictionary(x => x.r.Id);
        var body = rows.Select(r => { return new { r.Id }; });
        var either = flag ? one : null;
        foreach (var each in query) { }
        var keys = rows.GroupBy(r => new { r.Id });
        var task = Task.FromResult(new { A = 1 });
        var fixedRows = Enumerable.Where(query, x => x.r.Ok);
        var pairs = query.Zip(numbers);
        var flipped = Enumerable.Zip(numbers, query);
        var second = numbers.Zip(query, (n, x) => x);
        var many = numbers.SelectMany(n => new[] { new { N = n } }, (n, x) => x).ToList();
        var inner = Enumerable.Join(numbers, query, n => n, x => x.r.Id, (n, x) => x);

        var count = query.Count();
        var others = Enumerable.Range(0, 10).ExceptBy(new[] { new { A = 1 } }, i => new { A = i });
        var rest = Enumerable.ExceptBy(numbers, new[] { new { A = 1 } }, i => new { A = i });
        var firsts = Enumerable.DistinctBy(numbers, i => new { A = i });
        var halves = numbers.Zip(query, (n, x) => n);
        var wholes = query.Zip(numbers, (x, n) => n);
        var ids = query.Select(x => x.r.Id).ToList();
        var typed = from Row x in query select x;
        var names = query.ToDictionary(x => x.r.Id, x => x.r.Name);
        var counts = from x in query group x by x.r.Id into g select new Total(g.Key);
        var joined = rows.Join(byId, r => new { r.Id }, o => new { Id = o.Key }, (r, o) => r);
        var url = Url.Action("List", new { id = 1 });
        var text = one != null ? "a" : "b";
        var row = one.A;
        Func<int> nested = () => { var inner = new { A = 1 }; return inner.A; };
    } }
    """
    tied = tied_locals(_functions("csharp", "cs", src)[0].fn_node)
    assert {a.name for a in tied.anonymous} == {
        *("one", "items", "query", "groups", "found"),
        *("lookup", "body", "either", "each", "keys", "task", "fixedRows"),
        *("pairs", "flipped", "second", "inner", "many"),
    }


def test_csharp_local_function_uses():
    src = """
    class C { int F(Row row) {
        Add(1);
        this.Add(2, new { Add = 1 }, new T { Add = 1 }, Add: 1);
        rows.ForEach(r => Add(r.Id));
        return Count(3, out var x);
        void Add(int x) { Count(x, out var y); }
        int Count(int n, out int m) => m = n == 0 ? 0 : Same<int>(n);
        T Same<T>(T t) => Same(t);
        ref int Slot() => ref Slot();
    } }
    """
    uses = tied_locals(_functions("csharp", "cs", src)[0].fn_node).local_functions
    assert sorted((u.line, u.name, u.declared_at, u.delegable) for u in uses) == [
        (3, "Add", 7, True),
        (5, "Add", 7, True),
        (6, "Count", 8, False),
        (7, "Count", 8, False),
        (8, "Same", 9, False),
        (9, "Same", 9, False),
        (10, "Slot", 10, False),
    ]
