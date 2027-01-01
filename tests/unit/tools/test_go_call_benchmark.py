from scripts.benchmark_go_calls import SOURCE, graph, score


def test_unique_pairs_missing_extra_and_unmapped():
    pairs = [(1, 2), (1, 2), (3, 2), (1, 4)]
    result = score(pairs, {1: "a", 2: "b", 3: "c"}, {("a", "b"), ("a", "c")})
    assert result == dict(
        hits=1,
        missing=[("c", "b")],
        extra=[("a", "c")],
        unmapped=[(1, 4)],
        recall=0.5,
        direct_overlap=0.5,
    )


def test_empty_has_no_rates():
    report = score([], {}, set())
    assert report["recall"] is report["direct_overlap"] is None


def test_fixture_baseline(tmp_path):
    (tmp_path / "sample.go").write_text(SOURCE)
    names, edges = graph(tmp_path, {"sample.go"})
    assert len(names) == 9
    assert (names["sample.go", 7], names["sample.go", 4]) in edges
    assert (names["sample.go", 8], names["sample.go", 5]) in edges


def test_unmapped_line_is_not_a_hit(tmp_path):
    (tmp_path / "sample.go").write_text("package sample\nfunc A() {}; func B() {}\n")
    names, _ = graph(tmp_path, {"sample.go"})
    assert ("sample.go", 2) not in names


def test_precision_excludes_unmapped_and_partial_callers():
    from scripts.benchmark_go_calls import precision

    names = {1: "a", 2: "b", 3: "c"}
    actual = {("a", "b"), ("a", "c"), ("b", "c"), ("c", "a")}
    report = score([(1, 2), (2, 4)], names, actual)
    assert precision({1, 2}, names, actual, report) == dict(
        complete_callers=1, scored_edges=2, precision=0.5
    )
    assert precision({2}, names, actual, report)["precision"] is None
