"""A patched C/C++ graph is kept unless a moved include reach can change another file."""

from __future__ import annotations

import random
from types import SimpleNamespace

import networkx as nx
import pytest

from repowise.core.pipeline.incremental import include_reach


def include_reach_refusal(graph, seed, parsed, scope=()) -> str | None:
    """Why only a full build will do; a widened patch still counts as kept."""
    return include_reach.include_reach_verdict(graph, seed, parsed, scope).refusal


_BASES_REASON = "a.cpp: a base of its classes can bind or be followed differently"


def _parsed(*paths: str, language: str = "cpp") -> dict[str, SimpleNamespace]:
    return {
        p: SimpleNamespace(
            file_info=SimpleNamespace(language=language, is_test=False), symbols=[], heritage=[]
        )
        for p in paths
    }


def _symbol(
    name: str,
    *,
    parent: str | None = None,
    declaration: bool = False,
    kind: str = "function",
    returns: str = "void",
    lines: tuple[int, int] = (1, 1),
) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        parent_name=parent,
        is_declaration=declaration,
        kind=kind,
        language="cpp",
        signature=f"{name}() -> {returns}",
        start_line=lines[0],
        end_line=lines[1],
    )


def _seed(edges: list[tuple[str, str, str]]) -> dict[str, list]:
    nodes = sorted({n for u, v, _ in edges for n in (u, v)})
    return {
        "nodes": [(n, {}) for n in nodes],
        "edges": [(u, v, {"edge_type": kind}) for u, v, kind in edges],
    }


def _graph(edges: list[tuple[str, str, str]]) -> nx.DiGraph:
    graph = nx.DiGraph()
    graph.add_edges_from((u, v, {"edge_type": kind}) for u, v, kind in edges)
    return graph


def test_a_new_include_of_an_already_reached_header_keeps_the_patch() -> None:
    before = [("a.cpp", "b.h", "imports"), ("b.h", "c.h", "imports")]
    after = [*before, ("a.cpp", "c.h", "imports")]

    assert (
        include_reach_refusal(_graph(after), _seed(before), _parsed("a.cpp", "b.h", "c.h")) is None
    )


def test_a_type_use_that_reaches_a_new_header_refuses() -> None:
    before = [("a.cpp", "b.h", "imports")]
    after = [*before, ("b.h", "c.h", "type_use")]

    reason = include_reach_refusal(_graph(after), _seed(before), _parsed("a.cpp", "b.h", "c.h"))

    assert reason == "b.h: the files its includes reach changed"


def test_an_inferred_type_use_carries_no_reach() -> None:
    before = [("a.cpp", "b.h", "imports")]
    graph = _graph(before)
    graph.add_edge("b.h", "c.h", edge_type="type_use", no_scope_widening=True)

    assert include_reach_refusal(graph, _seed(before), _parsed("a.cpp", "b.h", "c.h")) is None


def test_a_deleted_header_that_bridged_to_another_refuses() -> None:
    """a.cpp reached c.h only through r.h; with r.h gone it no longer does."""
    before = [
        ("main.cpp", "a.cpp", "imports"),
        ("a.cpp", "r.h", "imports"),
        ("r.h", "c.h", "imports"),
    ]
    after = [("main.cpp", "a.cpp", "imports")]

    reason = include_reach_refusal(
        _graph(after), _seed(before), _parsed("main.cpp", "a.cpp", "c.h")
    )

    assert reason == "a.cpp: the files its includes reach changed"


def test_a_translation_unit_nobody_includes_keeps_the_patch_when_it_reaches_a_new_header() -> None:
    """Only a.cpp reads its own reach, and a.cpp was re-resolved."""
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "locks.h", "imports"), ("locks.h", "macros.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "locks.h", "macros.h")
    parsed["a.cpp"].symbols = [_symbol("run", parent="Joint")]
    parsed["locks.h"].symbols = [_symbol("Lock", parent="Guard")]

    assert include_reach_refusal(_graph(after), _seed(before), parsed) is None


def test_a_translation_unit_that_another_file_includes_refuses() -> None:
    before = [("a.cpp", "a.h", "imports"), ("unity.cpp", "a.cpp", "imports")]
    after = [*before, ("a.cpp", "locks.h", "imports")]

    reason = include_reach_refusal(
        _graph(after), _seed(before), _parsed("a.cpp", "a.h", "locks.h", "unity.cpp")
    )

    assert reason == "a.cpp: the files its includes reach changed"


def test_a_new_header_declaring_what_the_unit_defines_refuses() -> None:
    """The declaration may now pair with this definition, moving calls elsewhere."""
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "api.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "api.h")
    parsed["a.cpp"].symbols = [_symbol("open", parent="File")]
    parsed["api.h"].symbols = [_symbol("open", parent="File", declaration=True)]

    reason = include_reach_refusal(_graph(after), _seed(before), parsed)

    assert reason == "a.cpp: a file its includes reach declares what it defines"


def test_a_new_header_declaring_a_function_whose_namespace_the_unit_names_refuses() -> None:
    """``int geo::area() {}`` is a method of ``geo`` for the parser, and its declaration is not."""
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "geo.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "geo.h")
    parsed["a.cpp"].symbols = [_symbol("area", parent="geo", kind="method")]
    parsed["geo.h"].symbols = [_symbol("area", declaration=True)]

    reason = include_reach_refusal(_graph(after), _seed(before), parsed)

    assert reason == "a.cpp: a file its includes reach declares what it defines"


def test_a_dropped_header_declaring_what_the_unit_defines_refuses() -> None:
    before = [("a.cpp", "a.h", "imports"), ("a.h", "api.h", "imports")]
    after = [("a.cpp", "b.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "b.h", "api.h")
    parsed["a.cpp"].symbols = [_symbol("open")]
    parsed["api.h"].symbols = [_symbol("open", declaration=True)]

    reason = include_reach_refusal(_graph(after), _seed(before), parsed)

    assert reason == "a.cpp: a file its includes reach declares what it defines"


def test_a_direct_include_of_a_reached_declaring_header_refuses() -> None:
    """Pairing prefers a definition whose file includes the header directly."""
    before = [("a.cpp", "b.h", "imports"), ("b.h", "api.h", "imports")]
    after = [*before, ("a.cpp", "api.h", "imports")]
    parsed = _parsed("a.cpp", "b.h", "api.h")
    parsed["a.cpp"].symbols = [_symbol("open")]
    parsed["api.h"].symbols = [_symbol("open", declaration=True)]

    reason = include_reach_refusal(_graph(after), _seed(before), parsed)

    assert reason == "a.cpp: a file its includes reach declares what it defines"


def test_a_base_that_binds_differently_refuses() -> None:
    """An inherited-member call elsewhere walks the class's bases, which the patch moved."""
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "base.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "base.h")
    seed = _seed(before)
    seed["edges"].append(("a.cpp::Impl", "a.h::Base", {"edge_type": "extends"}))
    graph = _graph(after)
    graph.add_edge("a.cpp::Impl", "base.h::Base", edge_type="extends")

    reason = include_reach_refusal(graph, seed, parsed)

    assert reason == _BASES_REASON


def test_a_base_resolved_into_a_dropped_header_refuses() -> None:
    """The class's bases are filtered by its file's reach, whatever name bound them."""
    before = [("a.cpp", "a.h", "imports"), ("a.h", "base.h", "imports")]
    after = [("a.cpp", "b.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "b.h", "base.h")
    parsed["a.cpp"].heritage = [SimpleNamespace(child_name="Impl", parent_name="Alias")]
    graph = _graph(after)
    seed = _seed(before)
    seed["edges"].append(("a.cpp::Impl", "base.h::Base", {"edge_type": "extends"}))

    graph.add_edge("a.cpp::Impl", "base.h::Base", edge_type="extends")

    reason = include_reach_refusal(graph, seed, parsed)

    assert reason == _BASES_REASON


def test_a_class_whose_bases_live_elsewhere_keeps_the_patch() -> None:
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "locks.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "locks.h")
    parsed["a.cpp"].heritage = [SimpleNamespace(child_name="Impl", parent_name="Base")]
    parsed["locks.h"].symbols = [_symbol("Lock")]
    graph = _graph(after)
    graph.add_edge("a.cpp::Impl", "a.h::Base", edge_type="extends")
    seed = _seed(before)
    seed["edges"].append(("a.cpp::Impl", "a.h::Base", {"edge_type": "extends"}))

    assert include_reach_refusal(graph, seed, parsed) is None


def test_an_added_file_has_no_earlier_reach_to_compare() -> None:
    before = [("a.cpp", "b.h", "imports")]
    after = [*before, ("new.cpp", "b.h", "imports")]

    assert (
        include_reach_refusal(_graph(after), _seed(before), _parsed("a.cpp", "b.h", "new.cpp"))
        is None
    )


def test_other_languages_are_not_compared() -> None:
    before = [("a.py", "b.py", "imports")]
    after = [("a.py", "c.py", "imports")]

    parsed = _parsed("a.py", "b.py", "c.py", language="python")
    assert include_reach_refusal(_graph(after), _seed(before), parsed) is None


def test_an_objective_c_file_whose_reach_moved_refuses() -> None:
    """An Objective-C++ definition pairs with a header its includes reach."""
    before = [("view.mm", "view.h", "imports")]
    after = [*before, ("view.h", "c.h", "imports")]
    parsed = {**_parsed("view.mm", "view.h", language="objectivec"), **_parsed("c.h")}

    reason = include_reach_refusal(_graph(after), _seed(before), parsed)

    assert reason == "view.h: the files its includes reach changed"


def test_a_pass_that_runs_after_import_resolution_carries_no_reach() -> None:
    """A full build reads import targets before it pairs headers with sources."""
    before = [("a.cpp", "b.h", "imports")]
    graph = _graph(before)
    graph.add_edge("b.h", "b.cpp", edge_type="imports", hint_source="header_source_pair")
    graph.add_edge("b.cpp", "c.h", edge_type="imports")

    assert (
        include_reach_refusal(graph, _seed(before), _parsed("a.cpp", "b.h", "b.cpp", "c.h")) is None
    )


def test_an_edge_with_no_type_carries_reach_as_an_import() -> None:
    before = [("a.cpp", "b.h", "imports")]
    graph = _graph(before)
    graph.add_edge("b.h", "c.h")

    reason = include_reach_refusal(graph, _seed(before), _parsed("a.cpp", "b.h", "c.h"))

    assert reason == "b.h: the files its includes reach changed"


def test_every_import_target_edge_type_carries_reach() -> None:
    from repowise.core.ingestion.graph._scoped import IMPORT_TARGET_EDGE_TYPES

    for edge_type in IMPORT_TARGET_EDGE_TYPES:
        before = [("a.cpp", "b.h", "imports")]
        after = [*before, ("b.h", "c.h", edge_type)]

        reason = include_reach_refusal(_graph(after), _seed(before), _parsed("a.cpp", "b.h", "c.h"))

        assert reason == "b.h: the files its includes reach changed", edge_type


# a.cpp is the only unit of a.h and of the bridge.h it starts to include, so
# those headers' context moves with it and they are widened too.
_SOLE = ("a.h", "bridge.h")
_SCOPE = ("a.cpp",)
_ONLY_SOLE = include_reach.ReachVerdict(widen=frozenset(_SOLE))


def _verdict(graph, seed, parsed, scope=()):
    return include_reach.include_reach_verdict(graph, seed, parsed, scope)


def test_a_file_that_resolved_into_the_unit_is_re_resolved() -> None:
    """``auto w = make()`` in main.cpp reads ``make``'s return type where it is defined."""
    before = [("a.cpp", "a.h", "imports"), ("main.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "bridge.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "bridge.h", "main.cpp", "util.cpp")
    seed = _seed(before)
    seed["edges"] += [
        ("main.cpp::run", "a.cpp::make", {"edge_type": "calls"}),
        ("a.cpp::make", "util.cpp::helper", {"edge_type": "calls"}),
        ("a.cpp", "a.cpp::make", {"edge_type": "defines"}),
    ]
    graph = _graph(after)
    graph.add_edge("main.cpp::run", "a.cpp::make", edge_type="calls")

    verdict = _verdict(graph, seed, parsed, scope=("a.cpp",))

    assert verdict == include_reach.ReachVerdict(widen=frozenset({"main.cpp", "bridge.h"}))


def test_a_file_already_in_scope_is_not_widened_again() -> None:
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "bridge.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "bridge.h", "main.cpp")
    graph = _graph(after)
    graph.add_edge("main.cpp::run", "a.cpp::make", edge_type="calls")

    verdict = _verdict(graph, _seed(before), parsed, scope=("a.cpp", "main.cpp", *_SOLE))

    assert verdict == include_reach.ReachVerdict()


def test_file_level_edges_into_the_unit_widen_nothing() -> None:
    """A co-change or header pair edge names the file, not a symbol a site resolved to."""
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "bridge.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "bridge.h", "b.cpp")
    graph = _graph(after)
    graph.add_edge("b.cpp", "a.cpp", edge_type="co_changes")
    graph.add_edge("a.h", "a.cpp", edge_type="imports", hint_source="header_source_pair")

    assert _verdict(graph, _seed(before), parsed, scope=_SCOPE) == _ONLY_SOLE


def test_users_come_from_both_the_seed_and_the_patched_graph() -> None:
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "bridge.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "bridge.h", "old.cpp", "new.cpp")
    seed = _seed(before)
    seed["edges"].append(("old.cpp::run", "a.cpp::make", {"edge_type": "calls"}))
    graph = _graph(after)
    graph.add_edge("new.cpp::run", "a.cpp::make", edge_type="calls")

    verdict = _verdict(graph, seed, parsed, scope=_SCOPE)

    assert verdict.widen == frozenset({"old.cpp", "new.cpp", *_SOLE})


def test_a_call_settled_on_another_overload_of_a_unit_definition_is_a_user() -> None:
    """The return type is read off the unit's body before overload selection moves the edge."""
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "bridge.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "bridge.h", "b.cpp", "main.cpp")
    parsed["a.cpp"].symbols = [_symbol("make")]
    graph = _graph(after)
    graph.add_node("b.cpp::make", name="make", parent_name=None)
    graph.add_edge("main.cpp::run", "b.cpp::make", edge_type="calls")

    assert _verdict(graph, _seed(before), parsed, scope=_SCOPE).widen == frozenset(
        {"main.cpp", *_SOLE}
    )


def test_a_deleted_include_widens_to_the_units_users() -> None:
    before = [("a.cpp", "a.h", "imports"), ("a.cpp", "alias.h", "imports")]
    after = [("a.cpp", "a.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "main.cpp")
    graph = _graph(after)
    graph.add_edge("main.cpp::run", "a.cpp::make", edge_type="calls")

    assert _verdict(graph, _seed(before), parsed, scope=_SCOPE).widen == frozenset(
        {"main.cpp", "a.h"}
    )


def test_a_dispatch_edge_is_no_user() -> None:
    """The dispatch pass draws it from heritage on every build; no site read the unit."""
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "bridge.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "bridge.h", "Base.java")
    graph = _graph(after)
    graph.add_edge("Base.java::Base::run", "a.cpp::Worker::run", edge_type="dispatches_to")

    assert _verdict(graph, _seed(before), parsed, scope=_SCOPE) == _ONLY_SOLE


# A header reads what every translation unit including it reaches.


def _fragment_case(
    *extra: tuple[str, str, str],
) -> tuple[nx.DiGraph, dict[str, list], dict[str, SimpleNamespace]]:
    before = [("a.cpp", "a.h", "imports"), ("a.cpp", "frag.inl", "imports"), *extra]
    after = [*before, ("a.cpp", "bridge.h", "imports")]
    files = {"a.cpp", "a.h", "frag.inl", "bridge.h"} | {n for e in extra for n in e[:2]}
    return _graph(after), _seed(before), _parsed(*sorted(files))


def test_the_headers_a_moved_unit_alone_includes_are_widened() -> None:
    graph, seed, parsed = _fragment_case()

    verdict = _verdict(graph, seed, parsed, scope=("a.cpp",))

    assert verdict.widen == frozenset({"a.h", "frag.inl", "bridge.h"})


def test_a_header_another_unit_includes_without_the_new_file_keeps_its_context() -> None:
    """The units' shared reach is what moves, and the other unit lacks bridge.h."""
    graph, seed, parsed = _fragment_case(("b.cpp", "frag.inl", "imports"))

    verdict = _verdict(graph, seed, parsed, scope=("a.cpp",))

    assert verdict.widen == frozenset({"a.h", "bridge.h"})


def test_a_header_whose_other_unit_already_reached_the_file_is_widened() -> None:
    graph, seed, parsed = _fragment_case(
        ("b.cpp", "frag.inl", "imports"), ("b.cpp", "bridge.h", "imports")
    )

    verdict = _verdict(graph, seed, parsed, scope=("a.cpp",))

    # bridge.h reads frag.inl through its own context: both its units reach it.
    assert verdict.widen == frozenset({"a.h", "frag.inl", "b.cpp", "bridge.h"})


def test_a_test_unit_moves_no_context() -> None:
    before = [("tests/a_test.cpp", "frag.inl", "imports")]
    after = [*before, ("tests/a_test.cpp", "bridge.h", "imports")]
    parsed = _parsed("tests/a_test.cpp", "frag.inl", "bridge.h")

    verdict = _verdict(_graph(after), _seed(before), parsed, scope=("tests/a_test.cpp",))

    assert verdict == include_reach.ReachVerdict()


def test_the_headers_includers_and_users_are_widened_too() -> None:
    """Another file reads the header's context for a receiver declared there."""
    graph, seed, parsed = _fragment_case(("main.cpp", "a.h", "imports"))
    graph.add_edge("util.cpp::run", "frag.inl::make", edge_type="calls")
    parsed |= _parsed("util.cpp")

    verdict = _verdict(graph, seed, parsed, scope=("a.cpp",))

    assert verdict.widen == frozenset({"frag.inl", "bridge.h", "util.cpp"})


def test_a_header_whose_base_enters_its_context_refuses() -> None:
    graph, seed, parsed = _fragment_case(("frag.inl::Derived", "bridge.h::Base", "extends"))

    reason = include_reach_refusal(graph, seed, parsed, scope=("a.cpp",))

    assert reason == "frag.inl: a base of its classes can be followed differently"


def test_a_header_that_many_files_share_is_walked_once() -> None:
    reads: list[str] = []

    class Counted(dict):
        def get(self, key, default=None):
            reads.append(key)
            return super().get(key, default)

    parts = {f"part{n}.h" for n in range(50)}
    units = [f"unit{n}.cpp" for n in range(50)]
    includes = Counted({"all.h": parts} | {unit: {"all.h"} for unit in units})
    assert include_reach._reach_of(units, includes) == {"all.h"} | parts
    assert len(reads) == len(units) + 1 + len(parts)


@pytest.mark.parametrize("seed", range(20))
def test_one_walk_finds_the_headers_that_a_walk_per_unit_finds(seed: int) -> None:
    """Include cycles, languages mixed, files gone from the repository, and more than one moved."""
    rng = random.Random(seed)
    languages = {"h": "cpp", "cpp": "cpp", "c": "c", "py": "python", "ts": "typescript"}
    paths = [f"f{n}.{rng.choice([*languages, 'h', 'h'])}" for n in range(40)]
    parsed = {}
    for path in paths[4:]:
        parsed |= _parsed(path, language=languages[path.rsplit(".", 1)[1]])

    def contexts() -> include_reach._Contexts:
        reach: dict[str, set[str]] = {}
        for _ in range(45):
            source, target = rng.sample(paths, 2)
            reach.setdefault(source, set()).add(target)
        scan = SimpleNamespace(reach=reach)
        return include_reach._Contexts(scan, include_reach._reversed(reach), {}, bool, {})

    graphs = (contexts(), contexts())
    moved = set(rng.sample(paths, 3))
    units = moved | {
        unit for path in moved for g in graphs for unit in include_reach._reach(path, g.includers)
    }
    reached = {h for unit in units for g in graphs for h in include_reach._reach(unit, g.scan.reach)}

    found = include_reach._context_candidates(moved, parsed, graphs)

    assert found == sorted(h for h in reached if h in parsed and h.endswith(".h"))
    assert found


def test_symbol_uses_are_read_only_once_an_include_moved(monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[int] = []
    real = include_reach._uses
    monkeypatch.setattr(include_reach, "_uses", lambda *a: reads.append(1) or real(*a))
    edges = [("a.cpp", "b.h", "imports"), ("main.cpp::go", "a.cpp::run", "calls")]
    parsed = _parsed("a.cpp", "b.h", "c.h", "main.cpp")

    kept = _verdict(_graph(edges), _seed(edges[:1]), parsed)
    assert (kept, reads) == (include_reach.ReachVerdict(), [])

    moved = _verdict(_graph([*edges, ("a.cpp", "c.h", "imports")]), _seed(edges), parsed)
    assert reads
    assert "main.cpp" in moved.widen
