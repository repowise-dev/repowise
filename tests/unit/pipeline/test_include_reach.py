"""A patched C/C++ graph is kept unless a moved include reach can change another file."""

from __future__ import annotations

from types import SimpleNamespace

import networkx as nx

from repowise.core.pipeline.incremental import include_reach


def include_reach_refusal(graph, seed, parsed, texts: dict[str, str] | None = None) -> str | None:
    return include_reach.include_reach_refusal(
        graph, seed, parsed, lambda p: (texts or {}).get(p, "")
    )


def _parsed(*paths: str, language: str = "cpp") -> dict[str, SimpleNamespace]:
    return {
        p: SimpleNamespace(file_info=SimpleNamespace(language=language), symbols=[], heritage=[])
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


def test_a_new_header_naming_a_base_of_the_units_class_refuses() -> None:
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "base.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "base.h")
    parsed["a.cpp"].heritage = [SimpleNamespace(child_name="Impl", parent_name="ns::Base<int>")]
    parsed["base.h"].symbols = [_symbol("Base", kind="class")]

    reason = include_reach_refusal(_graph(after), _seed(before), parsed)

    assert reason == "a.cpp: a file its includes reach can change a type it names for other files"


def test_a_base_resolved_into_a_dropped_header_refuses() -> None:
    """The class's bases are filtered by its file's reach, whatever name bound them."""
    before = [("a.cpp", "a.h", "imports"), ("a.h", "base.h", "imports")]
    after = [("a.cpp", "b.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "b.h", "base.h")
    parsed["a.cpp"].heritage = [SimpleNamespace(child_name="Impl", parent_name="Alias")]
    graph = _graph(after)
    seed = _seed(before)
    seed["edges"].append(("a.cpp::Impl", "base.h::Base", {"edge_type": "extends"}))

    reason = include_reach_refusal(graph, seed, parsed)

    assert reason == "a.cpp: a file its includes reach can move a base of its classes"


def test_a_class_whose_bases_live_elsewhere_keeps_the_patch() -> None:
    before = [("a.cpp", "a.h", "imports")]
    after = [*before, ("a.cpp", "locks.h", "imports")]
    parsed = _parsed("a.cpp", "a.h", "locks.h")
    parsed["a.cpp"].heritage = [SimpleNamespace(child_name="Impl", parent_name="Base")]
    parsed["locks.h"].symbols = [_symbol("Lock")]
    graph = _graph(after)
    graph.add_edge("a.cpp::Impl", "a.h::Base", edge_type="extends")

    assert include_reach_refusal(graph, _seed(before), parsed) is None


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


_TYPE_REASON = "a.cpp: a file its includes reach can change a type it names for other files"


def _unit_gains(header: str) -> tuple[nx.DiGraph, dict[str, list]]:
    before = [("a.cpp", "a.h", "imports")]
    return _graph([*before, ("a.cpp", header, "imports")]), _seed(before)


def test_a_new_header_declaring_a_return_type_of_the_unit_refuses() -> None:
    """``auto w = make()`` elsewhere reads ``Widget`` where ``make`` is defined."""
    graph, seed = _unit_gains("rival.h")
    parsed = _parsed("a.cpp", "a.h", "rival.h")
    parsed["a.cpp"].symbols = [_symbol("make", returns="Widget")]
    parsed["rival.h"].symbols = [_symbol("Widget", kind="struct")]

    assert include_reach_refusal(graph, seed, parsed) == _TYPE_REASON


def test_a_return_type_the_unit_aliases_refuses() -> None:
    """The alias chain ends in the unit's direct includes, which moved."""
    graph, seed = _unit_gains("bridge.h")
    parsed = _parsed("a.cpp", "a.h", "bridge.h")
    parsed["a.cpp"].symbols = [_symbol("make", returns="Result")]
    texts = {"a.cpp": "using Result = Widget;\nResult make() { return {}; }\n"}

    assert include_reach_refusal(graph, seed, parsed, texts) == _TYPE_REASON


def test_a_return_type_a_direct_include_typedefs_refuses() -> None:
    graph, seed = _unit_gains("bridge.h")
    parsed = _parsed("a.cpp", "a.h", "bridge.h")
    parsed["a.cpp"].symbols = [_symbol("make", returns="Handle")]
    texts = {"a.h": "typedef struct { int fd; } Handle;\n"}

    assert include_reach_refusal(graph, seed, parsed, texts) == _TYPE_REASON


def test_an_auto_return_refuses() -> None:
    graph, seed = _unit_gains("locks.h")
    parsed = _parsed("a.cpp", "a.h", "locks.h")
    parsed["a.cpp"].symbols = [_symbol("make", returns="auto")]

    assert include_reach_refusal(graph, seed, parsed) == _TYPE_REASON


def test_a_field_type_of_a_class_the_unit_defines_refuses() -> None:
    """A chain hop through the class reads its fields' types in the unit."""
    graph, seed = _unit_gains("rival.h")
    parsed = _parsed("a.cpp", "a.h", "rival.h")
    parsed["a.cpp"].symbols = [_symbol("Impl", kind="class", lines=(2, 2))]
    parsed["rival.h"].symbols = [_symbol("Engine", kind="class")]
    texts = {"a.cpp": "#include <a.h>\nclass Impl { Engine engine; };\n"}

    assert include_reach_refusal(graph, seed, parsed, texts) == _TYPE_REASON


def test_an_unreadable_file_refuses_when_its_class_body_is_needed() -> None:
    graph, seed = _unit_gains("locks.h")
    parsed = _parsed("a.cpp", "a.h", "locks.h")
    parsed["a.cpp"].symbols = [_symbol("Impl", kind="class")]

    reason = include_reach.include_reach_refusal(graph, seed, parsed, lambda _path: None)

    assert reason == _TYPE_REASON


def test_return_types_nothing_moved_names_keep_the_patch() -> None:
    graph, seed = _unit_gains("locks.h")
    parsed = _parsed("a.cpp", "a.h", "locks.h")
    parsed["a.cpp"].symbols = [_symbol("make", returns="Status"), _symbol("count", returns="int")]
    parsed["locks.h"].symbols = [_symbol("Lock", kind="class")]
    texts = {"locks.h": "typedef int LockId;\nclass Lock {};\n"}

    assert include_reach_refusal(graph, seed, parsed, texts) is None
