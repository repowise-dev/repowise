"""A splice of a state the window budget cut short must equal the full recompute.

Each _BODY file holds 31 windows, so a 70-window budget keeps a.py and b.py,
stops at c.py and never reads d.py. The splice is taken only when the cut
would fall on the same file; otherwise the run falls back to the full pipeline.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from repowise.core.analysis.health.duplication.budget_cut import collection_order, splice_scope
from repowise.core.analysis.health.duplication.detector import clones_against_index
from repowise.core.analysis.health.duplication.limits import DuplicationLimits
from repowise.core.analysis.health.duplication.pair_index import load_pair_index
from tests.unit.health.test_duplication_incremental import (
    _BODY,
    WINDOW,
    _full,
    _incremental,
    _key,
    _parsed,
    _seed,
)

CUT = DuplicationLimits(time_budget_secs=0, max_total_windows=70)
_FILES = {"a.py": _BODY, "b.py": _BODY, "c.py": _BODY, "d.py": _BODY}
_TINY = "x = 1\n"


def _seed_cut(tmp_path: Path) -> Path:
    cache_dir = _seed(tmp_path, _FILES, limits=CUT)
    idx = load_pair_index(cache_dir, WINDOW, CUT)
    assert idx is not None and idx.window_budget_hit
    assert idx.budget_stop == "c.py" and idx.unread == {"d.py"}
    return cache_dir


def _splice(tmp_path: Path, cache_dir: Path, changed: set[str]) -> dict:
    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, changed, limits=CUT)
    assert _key(report) == _key(_full(parsed, limits=CUT))
    return report.diagnostics


def test_edit_before_the_cut_splices(tmp_path: Path):
    cache_dir = _seed_cut(tmp_path)
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))
    diagnostics = _splice(tmp_path, cache_dir, {"a.py"})
    assert diagnostics.get("incremental") is True
    assert diagnostics["window_budget_hit"] is True


def test_edit_after_the_cut_splices_without_reading_it(tmp_path: Path):
    cache_dir = _seed_cut(tmp_path)
    (tmp_path / "d.py").write_text(_BODY.replace("doit", "edited"))
    assert _splice(tmp_path, cache_dir, {"d.py"}).get("incremental") is True


def test_new_gated_file_before_the_cut_splices(tmp_path: Path):
    cache_dir = _seed_cut(tmp_path)
    (tmp_path / "aa.py").write_text(_TINY)
    assert _splice(tmp_path, cache_dir, {"aa.py"}).get("incremental") is True


def test_chained_splices_keep_the_cut(tmp_path: Path):
    cache_dir = _seed_cut(tmp_path)
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "first"))
    assert _splice(tmp_path, cache_dir, {"a.py"}).get("incremental") is True
    (tmp_path / "b.py").write_text(_BODY.replace("doit", "second"))
    assert _splice(tmp_path, cache_dir, {"b.py"}).get("incremental") is True


def test_shrinking_the_prefix_past_the_cut_falls_back(tmp_path: Path):
    # With b.py gated out, c.py fits and the full run stops at d.py instead.
    cache_dir = _seed_cut(tmp_path)
    (tmp_path / "b.py").write_text(_TINY)
    assert "incremental" not in _splice(tmp_path, cache_dir, {"b.py"})


def test_growing_the_prefix_past_the_budget_falls_back(tmp_path: Path):
    cache_dir = _seed_cut(tmp_path)
    (tmp_path / "a.py").write_text(_BODY + _BODY.replace("doit", "again"))
    assert "incremental" not in _splice(tmp_path, cache_dir, {"a.py"})


def test_edited_stop_file_falls_back(tmp_path: Path):
    cache_dir = _seed_cut(tmp_path)
    (tmp_path / "c.py").write_text(_TINY)
    assert "incremental" not in _splice(tmp_path, cache_dir, {"c.py"})


def test_an_unchanged_file_crossing_the_cut_falls_back(tmp_path: Path):
    # Same files, d.py now collected before c.py: the state is not this run's.
    cache_dir = _seed_cut(tmp_path)
    by_path = {pf.file_info.path: pf for pf in _parsed(tmp_path)}
    parsed = [by_path[p] for p in ("a.py", "b.py", "d.py", "c.py")]
    report = _incremental(parsed, cache_dir, set(), limits=CUT)
    assert "incremental" not in report.diagnostics
    assert _key(report) == _key(_full(parsed, limits=CUT))


def _read_only(tmp_path: Path, cache_dir: Path, path: str):
    parsed = [pf for pf in _parsed(tmp_path) if pf.file_info.path == path]
    return clones_against_index(parsed, None, cache_dir, window_tokens=WINDOW, limits=CUT)


def test_read_only_splice_answers_over_a_cut_state_and_states_its_coverage(tmp_path: Path):
    cache_dir = _seed_cut(tmp_path)
    report = _read_only(tmp_path, cache_dir, "a.py")
    assert report is not None
    # b.py is indexed; c.py (the stop) and d.py were never read, so no pair names them.
    assert _file_pairs(report) == {("a.py", "b.py")}
    assert report.diagnostics["window_budget_hit"] is True
    assert report.coverage == {
        "complete": False,
        "files_indexed": 2,
        "files_unread": 2,
        "by_origin": {"production": {"indexed": 2, "unread": 2}},
        "windows_indexed": load_pair_index(cache_dir, WINDOW, CUT).total_windows,
        "window_budget": 70,
    }


def test_read_only_splice_reads_a_file_the_cut_left_unread(tmp_path: Path):
    cache_dir = _seed_cut(tmp_path)
    report = _read_only(tmp_path, cache_dir, "d.py")
    assert report is not None
    assert _file_pairs(report) == {("a.py", "d.py"), ("b.py", "d.py")}


def test_read_only_splice_over_a_whole_index_is_complete(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY})
    report = clones_against_index(
        [pf for pf in _parsed(tmp_path) if pf.file_info.path == "a.py"],
        None,
        cache_dir,
        window_tokens=WINDOW,
    )
    assert report is not None and report.coverage["complete"] is True
    assert report.coverage["files_unread"] == 0


def _scope(changed: set[str], unread: set[str], stop: str = "c.py"):
    index = SimpleNamespace(
        budget_stop=stop,
        files={p: "h" for p in ("a.py", "b.py", "c.py", "d.py")},
        nonsurvivors=set(),
        unread=unread,
    )
    parsed = [
        SimpleNamespace(file_info=SimpleNamespace(path=p)) for p in ("a.py", "b.py", "c.py", "d.py")
    ]
    return splice_scope(index, parsed, changed)


def test_splice_scope_keeps_a_cut_that_holds():
    scope = _scope({"a.py"}, {"d.py"})
    assert scope is not None
    files, cut = scope
    assert [pf.file_info.path for pf in files] == ["a.py", "b.py"]
    assert cut.stop.file_info.path == "c.py" and cut.unread == {"d.py"}


def test_splice_scope_refuses_a_changed_stop_file():
    assert _scope({"c.py"}, {"d.py"}) is None


def test_splice_scope_refuses_an_unchanged_file_that_moved_across_the_cut():
    assert _scope(set(), {"b.py", "d.py"}) is None  # was unread, now before the stop
    assert _scope(set(), set()) is None  # was read, now after the stop


# Production code is collected before tests, so the cut lands on a test file.
# Path order would read test_a.py and x.py and stop at y.py; production-first
# reads x.py and y.py, stops at z.py and leaves test_a.py unread.
_MIXED = {"test_a.py": _BODY, "x.py": _BODY, "y.py": _BODY, "z.py": _BODY}


def _seed_mixed(tmp_path: Path) -> Path:
    cache_dir = _seed(tmp_path, _MIXED, limits=CUT)
    idx = load_pair_index(cache_dir, WINDOW, CUT)
    assert idx.budget_stop == "z.py" and idx.unread == {"test_a.py"}
    return cache_dir


def _file_pairs(report) -> set[tuple[str, str]]:
    return {(p.file_a, p.file_b) for p in report.pairs}


def test_collection_reads_production_then_tests_then_the_rest():
    paths = ["scripts/s.py", "vendor/v.py", "test_a.py", "x.py", "tests/t.py", "y.py"]
    parsed = [SimpleNamespace(file_info=SimpleNamespace(path=p)) for p in paths]
    ordered = [pf.file_info.path for pf in collection_order(parsed)]
    assert ordered == ["x.py", "y.py", "test_a.py", "tests/t.py", "scripts/s.py", "vendor/v.py"]


def test_the_budget_cuts_tests_before_production(tmp_path: Path):
    _seed_mixed(tmp_path)
    report = _full(_parsed(tmp_path), limits=CUT)
    assert report.diagnostics["window_budget_hit"] is True
    assert _file_pairs(report) == {("x.py", "y.py")}


def test_production_first_cut_splices_like_the_full_run(tmp_path: Path):
    cache_dir = _seed_mixed(tmp_path)
    (tmp_path / "x.py").write_text(_BODY.replace("doit", "edited"))
    assert _splice(tmp_path, cache_dir, {"x.py"}).get("incremental") is True
    (tmp_path / "test_a.py").write_text(_BODY.replace("doit", "edited"))
    assert _splice(tmp_path, cache_dir, {"test_a.py"}).get("incremental") is True


def test_a_cut_persisted_in_path_order_is_recomputed(tmp_path: Path, monkeypatch):
    # A state an older version wrote, collecting in path order.
    from repowise.core.analysis.health.duplication import budget_cut, detector

    with monkeypatch.context() as m:
        m.setattr(detector, "collection_order", list)
        m.setattr(budget_cut, "collection_order", list)
        cache_dir = _seed(tmp_path, _MIXED, limits=CUT)
    assert load_pair_index(cache_dir, WINDOW, CUT).budget_stop == "y.py"

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, set(), limits=CUT)
    assert "incremental" not in report.diagnostics
    assert _key(report) == _key(_full(parsed, limits=CUT))
    assert load_pair_index(cache_dir, WINDOW, CUT).budget_stop == "z.py"
