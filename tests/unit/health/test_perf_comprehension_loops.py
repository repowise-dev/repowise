"""A Python comprehension runs its element once per item: an I/O call there is
``io_in_loop``, and a helper call there is a loop entry of the cross-function
walk. A generator handed on or read once, and a constant or chunked iterable,
are not loops; under a statement loop nothing changes."""

from __future__ import annotations

from repowise.core.analysis.health.complexity import walk_file
from repowise.core.analysis.health.perf import collect_crossfn_io_in_loop

from .test_perf_crossfn import _build


def _walk(source: str):
    return walk_file("t.py", "python", source.encode())


def _io_lines(source: str) -> list[tuple[int, int, str]]:
    return [
        (h.line, h.loop_line, h.sink_call) for h in _walk(source).perf_hits if h.kind == "io_in_loop"
    ]


def _targets(source: str) -> dict[str, dict[str, int]]:
    return {f.function: dict(f.loop_call_targets) for f in _walk(source).perf_fn_facts}


_HEAD = "from sqlalchemy import select\n"


def test_sink_in_each_comprehension_kind_is_io_in_loop():
    src = _HEAD + (
        "def rows(session, ids):\n"
        "    a = [session.scalar(select(M).where(M.id == i)) for i in ids]\n"
        "    b = {session.scalar(select(M).where(M.id == i)) for i in ids}\n"
        "    c = {i: session.scalar(select(M).where(M.id == i)) for i in ids}\n"
        "    d = tuple(session.scalar(select(M).where(M.id == i)) for i in ids)\n"
        "    return a, b, c, d\n"
    )
    assert _io_lines(src) == [(n, n, "session.scalar") for n in (3, 4, 5, 6)]


def test_sink_in_a_comprehension_keeps_its_function_a_bare_sink():
    src = _HEAD + (
        "def rows(session, ids):\n"
        "    return [session.scalar(select(M).where(M.id == i)) for i in ids]\n"
    )
    (fact,) = _walk(src).perf_fn_facts
    # A caller's loop that reached it before still does.
    assert fact.bare_sink_kind == "db"


def test_helper_in_a_comprehension_is_a_loop_entry_at_the_comprehension_line():
    src = (
        "class Repo:\n"
        "    def page(self, session, page):\n"
        "        return Page(\n"
        "            items=tuple(\n"
        "                self._record(item, session) for item in page.items\n"
        "            ),\n"
        "        )\n"
        "    def related(self, session, apps):\n"
        "        return {a.id: app_record(a, session=session) for a in apps}\n"
    )
    facts = {f.function: f for f in _walk(src).perf_fn_facts}
    assert dict(facts["page"].loop_call_targets) == {"_record": 5}
    assert dict(facts["page"].loop_call_lines) == {5: 4}
    assert dict(facts["related"].loop_call_targets) == {"app_record": 9}


def test_generator_not_iterated_here_is_not_a_loop():
    src = (
        "def handed_on(xs):\n"
        "    return (load(x) for x in xs)\n"
        "def first(xs):\n"
        "    return next(load(x) for x in xs)\n"
        "def bound(xs):\n"
        "    g = (load(x) for x in xs)\n"
        "    return g\n"
    )
    assert _targets(src) == {}


def test_constant_or_chunked_iterable_is_not_a_loop():
    src = _HEAD + (
        "def const(session):\n"
        "    return [session.scalar(select(M).where(M.k == k)) for k in ('a', 'b')]\n"
        "def chunks(session, ids):\n"
        "    return [session.execute(select(M).where(M.id.in_(c))) for c in batched(ids, 500)]\n"
        "def stepped(session, ids):\n"
        "    return [load(ids[i:i + 500]) for i in range(0, len(ids), 500)]\n"
    )
    assert _io_lines(src) == []
    assert all(not t for t in _targets(src).values())


def test_iterable_of_the_comprehension_runs_once():
    src = _HEAD + "def rows(session):\n    return [r.id for r in session.scalars(select(M)).all()]\n"
    assert _io_lines(src) == []


def test_comprehension_under_a_statement_loop_is_unchanged():
    src = (
        "def run(groups):\n"
        "    for xs in groups:\n"
        "        out = [helper(x) for x in xs]\n"
    )
    facts = {f.function: f for f in _walk(src).perf_fn_facts}
    # The ``for`` loop's line, as before comprehensions were read.
    assert dict(facts["run"].loop_call_lines) == {3: 2}


def test_other_loop_markers_stay_on_statement_loops():
    src = "BIG = [1, 2, 3]\ndef f(xs, big):\n    big = list(big)\n    return [x for x in xs if x in big]\n"
    assert [h.kind for h in _walk(src).perf_hits] == []


def test_crossfn_reaches_a_sink_through_a_generator_a_consumer_iterates(tmp_path):
    src = _HEAD + (
        "class Repo:\n"
        "    def _record(self, session, item):\n"
        "        return session.scalar(select(M).where(M.id == item.id))\n"
        "\n"
        "    def page(self, session, page):\n"
        "        return tuple(self._record(session, item) for item in page.items)\n"
    )
    walked, graph = _build(tmp_path, {"repo.py": src})
    (hit,) = [h for hs in collect_crossfn_io_in_loop(walked, graph).values() for h in hs]
    assert hit.function == "page"
    assert hit.path[0].endswith("::page")
    assert hit.path[-1].endswith("::_record")
    assert hit.loop_line == 7


def test_a_statement_loop_call_of_the_same_name_keeps_its_line():
    src = (
        "def run(xs, groups):\n"
        "    first = [helper(x) for x in xs]\n"
        "    for g in groups:\n"
        "        helper(g)\n"
    )
    facts = {f.function: f for f in _walk(src).perf_fn_facts}
    assert dict(facts["run"].loop_call_targets) == {"helper": 4}
    assert dict(facts["run"].loop_call_lines) == {4: 3}


def test_a_method_of_a_builtin_name_does_not_consume_a_generator():
    src = _HEAD + (
        "def store(cache, session, xs):\n"
        "    cache.set('k', (session.scalar(select(M)) for x in xs))\n"
        "def joined(session, xs):\n"
        "    return ', '.join(session.scalar(select(M).where(M.id == x)) for x in xs)\n"
    )
    assert [line for line, _loop, _sink in _io_lines(src)] == [5]


def test_calls_gather_runs_concurrently_are_not_a_loop_but_awaited_ones_are():
    src = _HEAD + (
        "async def fan(session, us):\n"
        "    return await asyncio.gather(*[session.scalar(select(M).where(M.id == u)) for u in us])\n"
        "async def serial(session, us):\n"
        "    return [await session.scalar(select(M).where(M.id == u)) for u in us]\n"
    )
    assert [line for line, _loop, _sink in _io_lines(src)] == [5]


def test_filter_and_inner_clauses_run_per_item_and_a_lambda_does_not():
    src = _HEAD + (
        "def rows(session, xs):\n"
        "    a = [x for x in xs if session.scalar(select(M).where(M.id == x))]\n"
        "    b = [y for x in xs for y in session.scalars(select(M).where(M.p == x))]\n"
        "    c = [lambda: session.scalar(select(M)) for x in xs]\n"
        "    return a, b, c\n"
    )
    assert [line for line, _loop, _sink in _io_lines(src)] == [3, 4]


def test_a_nested_comprehension_runs_per_item_of_the_outer_one():
    src = _HEAD + (
        "def grid(session, xs):\n"
        "    return [[session.scalar(select(M).where(M.id == y)) for y in x.ys] for x in xs]\n"
    )
    assert _io_lines(src) == [(3, 3, "session.scalar")]


def test_a_generator_compared_or_returned_runs_no_comprehension_below_it():
    src = _HEAD + (
        "def biggest(session, xs, other):\n"
        "    return max((session.scalar(select(M)) for x in xs), other)\n"
        "def lazy(session, groups):\n"
        "    return ([session.scalar(select(M).where(M.id == y)) for y in ys] for ys in groups)\n"
        "def keyed(session, xs):\n"
        "    return max((session.scalar(select(M).where(M.id == x)) for x in xs), key=len)\n"
    )
    assert [line for line, _loop, _sink in _io_lines(src)] == [7]


def test_a_constant_string_or_dict_is_no_comprehension_loop():
    src = _HEAD + (
        "def f(session):\n"
        "    a = [session.scalar(select(M).where(M.k == k)) for k in 'ab']\n"
        "    b = [session.scalar(select(M).where(M.k == k)) for k in {'a': 1}]\n"
        "    return a, b\n"
    )
    assert _io_lines(src) == []


def test_a_header_comprehension_on_the_statement_loop_line_keeps_its_loop_line():
    src = "def run(xs):\n    for item in (\n        [\n         guard(x) for x in xs]): stmt(item)\n"
    facts = {f.function: f for f in _walk(src).perf_fn_facts}
    assert dict(facts["run"].loop_call_targets) == {"guard": 4, "stmt": 4}
    # ``stmt`` runs per pass of the ``for`` on line 2, not of the comprehension on line 3.
    assert dict(facts["run"].loop_call_lines) == {4: 2}
