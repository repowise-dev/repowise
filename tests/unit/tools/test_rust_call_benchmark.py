"""Benchmark accounting and fixture checks without Cargo or a language server."""

import pytest

from scripts.benchmark_rust_calls import SOURCE, _local_line, graph, probes, score


def test_a_missing_edge_is_counted_even_if_the_graph_has_no_caller():
    names = {0: "first", 1: "second", 2: "wanted", 3: "other"}
    report = score({0: 2, 1: 2, 4: None}, names, {("first", "other")})
    assert report == {
        "sites": 3,
        "checked": 2,
        "hits": 0,
        "missing": [("first", "wanted"), ("second", "wanted")],
        "unexpected": [("first", "other")],
        "skipped_lines": [5],
    }


def test_a_hit_does_not_hide_an_extra_edge():
    result = score({0: 1}, {0: "run", 1: "ok"}, {("run", "ok"), ("run", "other")})
    assert result["hits"] == 1
    assert result["unexpected"] == [("run", "other")]


def test_only_single_local_definitions_count():
    loc = {"uri": "file:///lib.rs", "range": {"start": {"line": 2}}}
    assert _local_line(loc, loc["uri"]) == 2
    assert _local_line([loc], "file:///other.rs") is None
    assert _local_line([loc, loc], loc["uri"]) is None
    assert _local_line(None, loc["uri"]) is None


def test_markers_are_unambiguous():
    with pytest.raises(ValueError):
        probes("/*call*/x(/*call*/y())")
    with pytest.raises(ValueError):
        probes("/*call*/café()")


def test_fixture_maps_every_probe_to_a_distinct_caller(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/lib.rs").write_text(SOURCE)
    names, _ = graph(tmp_path)
    assert len({names[line] for line in probes(SOURCE)}) == 8


def test_expired_deadline_stops_even_with_queued_notifications():
    import queue

    from scripts.benchmark_rust_calls import _Server

    server = object.__new__(_Server)
    server.deadline = 0
    server.inbox = queue.Queue()
    server.inbox.put({"method": "window/logMessage"})
    with pytest.raises(TimeoutError):
        server.event()


def test_shared_declaration_lines_cannot_be_used_as_unique_targets(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/lib.rs").write_text("pub fn first() {} pub fn second() {}\n")
    names, _ = graph(tmp_path)
    assert 0 not in names


def test_extended_probes_map_to_distinct_callers_and_definitions(tmp_path):
    from scripts.benchmark_rust_calls import EXTENDED

    source = SOURCE + EXTENDED
    (tmp_path / "src").mkdir()
    (tmp_path / "src/lib.rs").write_text(source)
    names, _ = graph(tmp_path)
    sites = probes(source)
    assert len({names[line] for line in sites}) == 14
    assert set(probes(SOURCE)) < set(sites)
    assert any(name.endswith("::Render::render") for name in names.values())
    assert any(name.endswith("::Red::draw") for name in names.values())
