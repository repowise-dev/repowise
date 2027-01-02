"""Incremental duplication splice must reproduce the full recompute exactly.

Oracle pattern: every scenario seeds a repo, runs a full cached pass
(persisting the pair index), mutates the tree, then asserts the
incremental run (``changed_files=...``) equals a fresh full recompute
of the mutated tree — pairs as a multiset including token_count (the
merge stage accumulates it, so multiplicity drift would surface there),
plus duplication_pct and pairs_by_file.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.analysis.health.duplication import detect_clones, pair_index
from repowise.core.analysis.health.duplication.limits import DuplicationLimits
from repowise.core.analysis.health.duplication.pair_index import (
    _INDEX_FILENAME,
    load_pair_index,
)

WINDOW = 20
MIN_LINES = 4
# Deterministic limits: no wall-clock deadline in tests.
LIMITS = DuplicationLimits(time_budget_secs=0)


def _pf(tmp_path: Path, rel: str) -> SimpleNamespace:
    return SimpleNamespace(
        file_info=SimpleNamespace(path=rel, abs_path=str(tmp_path / rel), language="python"),
        symbols=[],
    )


_BODY = "\n".join(
    [
        "def doit(x, y, z):",
        "    if x:",
        "        a = x + y",
        "    else:",
        "        a = x - y",
        "    if z:",
        "        b = a * 2",
        "    else:",
        "        b = a - 1",
        "    return a + b + x + y + z",
        "",
    ]
)

_OTHER = "\n".join(
    [
        "def other(p, q):",
        "    total = 0",
        "    for i in range(p):",
        "        if i % 2:",
        "            total += i * q",
        "        else:",
        "            total -= i + q",
        "    return total",
        "",
    ]
)


def _write(tmp_path: Path, files: dict[str, str]) -> list[SimpleNamespace]:
    for rel, body in files.items():
        (tmp_path / rel).write_text(body)
    return [_pf(tmp_path, rel) for rel in sorted(files)]


def _parsed(tmp_path: Path) -> list[SimpleNamespace]:
    return [_pf(tmp_path, p.name) for p in sorted(tmp_path.glob("*.py"))]


def _key(report):
    return (
        sorted(
            Counter(
                (
                    p.file_a,
                    p.file_b,
                    p.a_start_line,
                    p.a_end_line,
                    p.b_start_line,
                    p.b_end_line,
                    p.token_count,
                    p.co_change_count,
                )
                for p in report.pairs
            ).items()
        ),
        report.duplication_pct,
        {f: len(ps) for f, ps in report.pairs_by_file.items()},
    )


def _full(parsed, limits=LIMITS):
    """Fresh full recompute, no cache — the oracle."""
    return detect_clones(parsed, window_tokens=WINDOW, min_lines=MIN_LINES, limits=limits)


def _incremental(parsed, cache_dir, changed, limits=LIMITS):
    return detect_clones(
        parsed,
        window_tokens=WINDOW,
        min_lines=MIN_LINES,
        limits=limits,
        cache_dir=cache_dir,
        changed_files=set(changed),
    )


def _seed(tmp_path: Path, files: dict[str, str], limits=LIMITS):
    """Initial full cached run; persists token cache + pair index."""
    parsed = _write(tmp_path, files)
    cache_dir = tmp_path / ".repowise"
    detect_clones(
        parsed, window_tokens=WINDOW, min_lines=MIN_LINES, limits=limits, cache_dir=cache_dir
    )
    assert (cache_dir / _INDEX_FILENAME).exists()
    return cache_dir


def test_modify_clone_member(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})
    (tmp_path / "a.py").write_text(_OTHER.replace("other", "mutated"))

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"a.py"})
    assert report.diagnostics.get("incremental") is True
    assert _key(report) == _key(_full(parsed))


def test_add_new_clone_file(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "c.py": _OTHER})
    (tmp_path / "d.py").write_text(_BODY.replace("doit", "added"))

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"d.py"})
    assert report.diagnostics.get("incremental") is True
    assert any({p.file_a, p.file_b} == {"a.py", "d.py"} for p in report.pairs)
    assert _key(report) == _key(_full(parsed))


def test_delete_clone_file(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})
    (tmp_path / "b.py").unlink()

    parsed = _parsed(tmp_path)
    # Deletions arrive via the parsed set shrinking, not changed_files.
    report = _incremental(parsed, cache_dir, set())
    assert report.diagnostics.get("incremental") is True
    assert not report.pairs
    assert _key(report) == _key(_full(parsed))


def test_rename_clone_file(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY})
    (tmp_path / "b.py").unlink()
    (tmp_path / "renamed.py").write_text(_BODY)

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"renamed.py"})
    assert report.diagnostics.get("incremental") is True
    assert any({p.file_a, p.file_b} == {"a.py", "renamed.py"} for p in report.pairs)
    assert _key(report) == _key(_full(parsed))


def test_noop_change_listed_as_changed(tmp_path: Path):
    files = {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER}
    cache_dir = _seed(tmp_path, files)
    (tmp_path / "a.py").write_text(_BODY)  # rewrite identical content

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"a.py"})
    assert report.diagnostics.get("incremental") is True
    assert _key(report) == _key(_full(parsed))


def test_intra_file_duplication_in_changed_file(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "c.py": _OTHER})
    intra = _BODY + "\n" + _BODY.replace("doit", "again")
    (tmp_path / "a.py").write_text(intra)

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"a.py"})
    assert report.diagnostics.get("incremental") is True
    assert any(p.is_intra_file for p in report.pairs)
    assert _key(report) == _key(_full(parsed))


def test_degenerate_bucket_shrinks_below_cap(tmp_path: Path):
    """Removing a member can revive a previously capped bucket's pairs."""
    lim = DuplicationLimits(time_budget_secs=0, max_bucket_windows=3)
    files = {f"{n}.py": _BODY for n in "abcd"}  # buckets of 4 > cap of 3
    cache_dir = _seed(tmp_path, files, limits=lim)
    baseline = load_pair_index(cache_dir, WINDOW, lim)
    assert baseline is not None and not baseline.pairs  # all degenerate

    (tmp_path / "d.py").unlink()  # buckets drop to 3 == cap -> pairs emerge
    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, set(), limits=lim)
    assert report.diagnostics.get("incremental") is True
    assert report.pairs
    assert _key(report) == _key(_full(parsed, limits=lim))


def test_degenerate_bucket_grows_past_cap(tmp_path: Path):
    """Adding a member can cap a bucket, removing unchanged-pair output."""
    lim = DuplicationLimits(time_budget_secs=0, max_bucket_windows=3)
    files = {f"{n}.py": _BODY for n in "abc"}  # buckets of 3 == cap -> pairs
    cache_dir = _seed(tmp_path, files, limits=lim)
    baseline = load_pair_index(cache_dir, WINDOW, lim)
    assert baseline is not None and baseline.pairs

    (tmp_path / "d.py").write_text(_BODY)  # buckets of 4 > cap
    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"d.py"}, limits=lim)
    assert report.diagnostics.get("incremental") is True
    assert not report.pairs
    assert _key(report) == _key(_full(parsed, limits=lim))


def test_chained_incremental_updates(tmp_path: Path):
    """The artifact rewritten by one splice must support the next."""
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})

    (tmp_path / "d.py").write_text(_BODY.replace("doit", "fourth"))
    parsed = _parsed(tmp_path)
    first = _incremental(parsed, cache_dir, {"d.py"})
    assert first.diagnostics.get("incremental") is True
    assert _key(first) == _key(_full(parsed))

    (tmp_path / "b.py").write_text(_OTHER.replace("other", "swapped"))
    parsed = _parsed(tmp_path)
    second = _incremental(parsed, cache_dir, {"b.py"})
    assert second.diagnostics.get("incremental") is True
    assert _key(second) == _key(_full(parsed))


def _stored_groups(cache_dir: Path, limits=LIMITS):
    """The pair index's raw and merged groups, keyed by path rather than id."""
    index = load_pair_index(cache_dir, WINDOW, limits)
    assert index is not None

    def by_path(groups):
        return {(index.paths[a], index.paths[b]): sorted(rows) for (a, b), rows in groups.items()}

    return by_path(index.pairs), by_path(index.merged)


def test_spliced_state_and_order_match_a_full_run(tmp_path: Path):
    """Each splice keeps the file pairs it did not touch as stored and re-merges
    the rest: the report, its pair order, and the stored raw and merged groups
    must all equal a fresh full run over the same tree."""
    both = _BODY + "\n" + _OTHER
    cache_dir = _seed(
        tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER, "d.py": _OTHER, "e.py": both}
    )
    steps = [
        ({"f.py": _BODY.replace("doit", "added")}, set(), {"f.py"}),
        ({"a.py": both.replace("other", "edited")}, set(), {"a.py"}),
        ({}, {"b.py"}, set()),
        ({"g.py": _OTHER, "c.py": _BODY}, {"d.py"}, {"g.py", "c.py"}),
    ]
    for step, (writes, deletes, changed) in enumerate(steps):
        for rel, body in writes.items():
            (tmp_path / rel).write_text(body)
        for rel in deletes:
            (tmp_path / rel).unlink()
        parsed = _parsed(tmp_path)
        report = _incremental(parsed, cache_dir, changed)
        assert report.diagnostics.get("incremental") is True

        oracle_dir = tmp_path / f"oracle{step}"
        oracle_dir.mkdir()
        for pf in parsed:
            (oracle_dir / pf.file_info.path).write_bytes(
                (tmp_path / pf.file_info.path).read_bytes()
            )
        oracle_parsed = _parsed(oracle_dir)
        oracle_cache = oracle_dir / ".repowise"
        oracle = detect_clones(
            oracle_parsed,
            window_tokens=WINDOW,
            min_lines=MIN_LINES,
            limits=LIMITS,
            cache_dir=oracle_cache,
        )
        assert _key(report) == _key(oracle)
        assert [_pair_order(p) for p in report.pairs] == [_pair_order(p) for p in oracle.pairs]
        assert _stored_groups(cache_dir) == _stored_groups(oracle_cache)


def _pair_order(p):
    return (p.file_a, p.file_b, p.a_start_line, p.a_end_line, p.b_start_line, p.b_end_line)


def test_gated_files_are_not_treated_as_new(tmp_path: Path, monkeypatch):
    """Files the seed run gated out (too small to window) must not count
    toward the changed-files guard on every later run."""
    from repowise.core.analysis.health.duplication import detector

    monkeypatch.setattr(detector, "_CHANGED_COUNT_FLOOR", 1)
    files = {"a.py": _BODY, "b.py": _BODY}
    files.update({f"tiny{i}.py": f"x = {i}\n" for i in range(6)})
    cache_dir = _seed(tmp_path, files)
    idx = load_pair_index(cache_dir, WINDOW, LIMITS)
    assert idx is not None and len(idx.nonsurvivors) == 6

    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))
    parsed = _parsed(tmp_path)
    # Only 1 real change; with the tiny files miscounted as new this
    # would exceed the floor of 1 and fall back.
    report = _incremental(parsed, cache_dir, {"a.py"})
    assert report.diagnostics.get("incremental") is True
    assert _key(report) == _key(_full(parsed))


def test_gated_file_growing_into_survivor(tmp_path: Path):
    """A previously gated file that changes into real content joins in."""
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "tiny.py": "x = 1\n"})
    (tmp_path / "tiny.py").write_text(_BODY.replace("doit", "grown"))

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"tiny.py"})
    assert report.diagnostics.get("incremental") is True
    assert any({p.file_a, p.file_b} == {"a.py", "tiny.py"} for p in report.pairs)
    assert _key(report) == _key(_full(parsed))


def test_too_many_changes_falls_back_to_full(tmp_path: Path, monkeypatch):
    from repowise.core.analysis.health.duplication import detector

    monkeypatch.setattr(detector, "_CHANGED_COUNT_FLOOR", 0)
    files = {f"f{i}.py": _BODY.replace("doit", f"fn{i}") for i in range(5)}
    cache_dir = _seed(tmp_path, files)
    for i in range(3):  # 3 of 5 changed > 20% threshold
        (tmp_path / f"f{i}.py").write_text(_OTHER.replace("other", f"fn{i}"))

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"f0.py", "f1.py", "f2.py"})
    assert "incremental" not in report.diagnostics
    assert _key(report) == _key(_full(parsed))


def test_limits_change_invalidates_artifact(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY})
    other_limits = DuplicationLimits(time_budget_secs=0, max_bucket_windows=128)
    assert load_pair_index(cache_dir, WINDOW, other_limits) is None

    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))
    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"a.py"}, limits=other_limits)
    assert "incremental" not in report.diagnostics
    assert _key(report) == _key(_full(parsed, limits=other_limits))


def test_missing_artifact_falls_back(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY})
    (cache_dir / _INDEX_FILENAME).unlink()

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"a.py"})
    assert "incremental" not in report.diagnostics
    assert _key(report) == _key(_full(parsed))
    # The fallback full run re-persists the artifact for next time.
    assert (cache_dir / _INDEX_FILENAME).exists()


def test_corrupt_artifact_falls_back(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY})
    (cache_dir / _INDEX_FILENAME).write_bytes(b"not a pickle")

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"a.py"})
    assert "incremental" not in report.diagnostics
    assert _key(report) == _key(_full(parsed))


def test_truncated_state_splices_to_the_same_cut(tmp_path: Path):
    """A window-budget-hit run splices only to the result a full run gives."""
    # Budget admits the first file's windows but trips on the second, so
    # the run persists a truncated state (an empty-window run would
    # return before persisting anything).
    lim = DuplicationLimits(time_budget_secs=0, max_total_windows=35)
    files = {"a.py": _BODY, "b.py": _BODY, "c.py": _BODY}
    cache_dir = _seed(tmp_path, files, limits=lim)
    idx = load_pair_index(cache_dir, WINDOW, lim)
    assert idx is not None and idx.window_budget_hit

    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))
    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"a.py"}, limits=lim)
    assert _key(report) == _key(_full(parsed, limits=lim))


def test_unchanged_token_cache_entries_survive_splice(tmp_path: Path):
    """The splice path must retain unchanged files' cache entries."""
    import hashlib

    from repowise.core.analysis.health.duplication.token_cache import (
        DuplicationTokenCache,
    )

    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))
    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"a.py"})
    assert report.diagnostics.get("incremental") is True

    cache = DuplicationTokenCache(cache_dir, WINDOW)
    cache.load()
    for rel in ("a.py", "b.py", "c.py"):
        digest = "python:" + hashlib.sha256((tmp_path / rel).read_bytes()).hexdigest()
        assert cache.get(digest) is not None, rel


def test_co_change_weight_applied_live_on_splice(tmp_path: Path):
    """Finalize must consume the CURRENT git_meta_map, not persisted state."""
    import json

    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})
    (tmp_path / "c.py").write_text(_OTHER.replace("other", "edited"))
    parsed = _parsed(tmp_path)
    meta = {
        "a.py": {
            "co_change_partners_json": json.dumps([{"file_path": "b.py", "co_change_count": 7, "frequency": 7}])
        }
    }
    report = detect_clones(
        parsed,
        meta,
        window_tokens=WINDOW,
        min_lines=MIN_LINES,
        limits=LIMITS,
        cache_dir=cache_dir,
        changed_files={"c.py"},
    )
    assert report.diagnostics.get("incremental") is True
    ab = [p for p in report.pairs if {p.file_a, p.file_b} == {"a.py", "b.py"}]
    assert ab and all(p.co_change_count == 7 for p in ab)


def _issue_3271_body() -> str:
    return "".join(
        f"result{i} = compute(alpha{i}, beta{i})\nname{i} = lookup(result{i}, gamma)\n"
        f"if name{i} == other:\n    done = finish(name{i}, result{i})\n"
        for i in range(6)
    )


def _pf_lang(tmp_path: Path, rel: str, language: str) -> SimpleNamespace:
    return SimpleNamespace(
        file_info=SimpleNamespace(path=rel, abs_path=str(tmp_path / rel), language=language),
        symbols=[],
    )


def test_incremental_does_not_pair_across_languages(tmp_path: Path):
    """Issue #3271: incremental splice must use grammar-scoped hash buckets too."""
    body = _issue_3271_body()
    (tmp_path / "a.py").write_text(body)
    (tmp_path / "b.ts").write_text(body)
    cache_dir = tmp_path / ".repowise"
    seed_parsed = [
        _pf_lang(tmp_path, "a.py", "python"),
        _pf_lang(tmp_path, "b.ts", "typescript"),
    ]
    detect_clones(
        seed_parsed,
        window_tokens=WINDOW,
        min_lines=3,
        limits=LIMITS,
        cache_dir=cache_dir,
    )
    assert (cache_dir / _INDEX_FILENAME).exists()
    # Touch one file so the splice path runs; oracle is a fresh full recompute.
    (tmp_path / "a.py").write_text(body + "\n# touch\n")
    parsed = [
        _pf_lang(tmp_path, "a.py", "python"),
        _pf_lang(tmp_path, "b.ts", "typescript"),
    ]
    report = _incremental(parsed, cache_dir, {"a.py"})
    assert report.diagnostics.get("incremental") is True
    cross = {(p.file_a, p.file_b) for p in report.pairs if p.file_a != p.file_b}
    assert cross == set()
    assert _key(report) == _key(_full(parsed))


def _against_index(parsed, cache_dir):
    from repowise.core.analysis.health.duplication.detector import clones_against_index

    return clones_against_index(
        parsed, None, cache_dir, window_tokens=WINDOW, min_lines=MIN_LINES, limits=LIMITS
    )


def _file_view(report, path):
    pairs = sorted(
        (p.file_a, p.file_b, p.a_start_line, p.a_end_line, p.b_start_line, p.b_end_line)
        for p in report.pairs_by_file.get(path, [])
    )
    return pairs, report.duplication_pct.get(path)


def test_against_index_reads_one_file_and_finds_partners_it_never_read(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})
    stored = {p.name: p.read_bytes() for p in cache_dir.iterdir()}
    one = [_pf(tmp_path, "a.py")]

    report = _against_index(one, cache_dir)
    assert report is not None
    assert _file_view(report, "a.py") == _file_view(_full(_parsed(tmp_path)), "a.py")
    assert _file_view(report, "a.py")[0]  # b.py was never read, yet pairs with a.py
    # Read-only: the index's clone state is left as it was.
    assert {p.name: p.read_bytes() for p in cache_dir.iterdir()} == stored


def test_against_index_rescores_an_edited_file(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})
    (tmp_path / "a.py").write_text(_OTHER.replace("other", "mutated"))

    report = _against_index([_pf(tmp_path, "a.py")], cache_dir)
    assert report is not None
    assert _file_view(report, "a.py") == _file_view(_full(_parsed(tmp_path)), "a.py")


def test_against_index_without_one_is_none(tmp_path: Path):
    _write(tmp_path, {"a.py": _BODY})
    assert _against_index([_pf(tmp_path, "a.py")], tmp_path / ".repowise") is None


# --- Whole-repo runs splice on the files whose bytes moved ------------------


def _whole(parsed, cache_dir, limits=LIMITS):
    """A cached run with no changed-file list, as a repo-wide re-score makes."""
    return detect_clones(
        parsed, window_tokens=WINDOW, min_lines=MIN_LINES, limits=limits, cache_dir=cache_dir
    )


def test_whole_run_on_an_unchanged_tree_splices(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})

    parsed = _parsed(tmp_path)
    report = _whole(parsed, cache_dir)
    assert report.diagnostics.get("incremental") is True
    assert _key(report) == _key(_full(parsed))


def test_whole_run_finds_the_edited_file_itself(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})
    (tmp_path / "c.py").write_text(_BODY.replace("doit", "copied"))
    (tmp_path / "b.py").unlink()

    parsed = _parsed(tmp_path)
    report = _whole(parsed, cache_dir)
    assert report.diagnostics.get("incremental") is True
    assert any({p.file_a, p.file_b} == {"a.py", "c.py"} for p in report.pairs)
    assert _key(report) == _key(_full(parsed))


def test_whole_run_sees_a_gated_file_grow_into_a_survivor(tmp_path: Path):
    # Too short for a window, so the seed records it as gated, by its bytes.
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "c.py": _OTHER, "tiny.py": "x = 1\n"})
    (tmp_path / "tiny.py").write_text(_BODY.replace("doit", "grown"))

    parsed = _parsed(tmp_path)
    report = _whole(parsed, cache_dir)
    assert any({p.file_a, p.file_b} == {"a.py", "tiny.py"} for p in report.pairs)
    assert _key(report) == _key(_full(parsed))


def test_whole_run_without_recorded_gated_keys_recomputes(tmp_path: Path):
    from repowise.core.analysis.health.duplication.pair_index import save_pair_index

    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})
    index = load_pair_index(cache_dir, WINDOW, LIMITS)
    index.nonsurvivor_keys = None  # an index written before the keys were kept
    save_pair_index(cache_dir, index)

    parsed = _parsed(tmp_path)
    report = _whole(parsed, cache_dir)
    assert report.diagnostics.get("incremental") is not True
    assert _key(report) == _key(_full(parsed))
    # The recompute records the keys, so the next whole run splices.
    assert load_pair_index(cache_dir, WINDOW, LIMITS).nonsurvivor_keys is not None


def test_a_changed_files_splice_keeps_the_keys_for_the_next_whole_run(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "c.py": _OTHER, "tiny.py": "x = 1\n"})
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))
    _incremental(_parsed(tmp_path), cache_dir, {"a.py"})
    (tmp_path / "tiny.py").write_text(_BODY.replace("doit", "grown"))

    parsed = _parsed(tmp_path)
    report = _whole(parsed, cache_dir)
    assert report.diagnostics.get("incremental") is True
    assert _key(report) == _key(_full(parsed))


def test_whole_run_with_an_unreadable_file_splices(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})
    # Listed by the parse but gone from disk: unreadable on both sides.
    parsed = [*_parsed(tmp_path), _pf(tmp_path, "missing.py")]
    _whole(parsed, cache_dir)

    report = _whole(parsed, cache_dir)
    assert report.diagnostics.get("incremental") is True
    assert _key(report) == _key(_full(parsed))


def test_whole_run_over_a_budget_cut_index_recomputes(tmp_path: Path):
    lim = DuplicationLimits(time_budget_secs=0, max_total_windows=35)
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _BODY}, limits=lim)
    assert load_pair_index(cache_dir, WINDOW, lim).budget_stop is not None

    parsed = _parsed(tmp_path)
    report = _whole(parsed, cache_dir, limits=lim)
    assert report.diagnostics.get("incremental") is not True
    assert _key(report) == _key(_full(parsed, limits=lim))


def _keys_of_a_fresh_full_run(tmp_path: Path, files: dict[str, str], limits=LIMITS):
    """The gated-file keys a full run over *files* records, in a scratch copy."""
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _seed(fresh, files, limits=limits)
    return load_pair_index(fresh / ".repowise", WINDOW, limits).nonsurvivor_keys


def test_a_clean_splice_persists_the_keys_a_full_run_would(tmp_path: Path):
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "c.py": _OTHER, "tiny.py": "x = 1\n"})
    after = {"a.py": _OTHER.replace("other", "edited"), "c.py": _OTHER, "tiny.py": "y = 2\n"}
    for rel, body in after.items():
        (tmp_path / rel).write_text(body)

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"a.py", "tiny.py"})
    assert report.diagnostics.get("incremental") is True
    assert _key(report) == _key(_full(parsed))
    index = load_pair_index(cache_dir, WINDOW, LIMITS)
    assert index.nonsurvivors == {"tiny.py"}
    assert index.nonsurvivor_keys == _keys_of_a_fresh_full_run(tmp_path, after)


def test_a_cut_splice_matches_the_oracle_and_records_no_keys(tmp_path: Path):
    lim = DuplicationLimits(time_budget_secs=0, max_total_windows=35)
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _BODY}, limits=lim)
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))

    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, {"a.py"}, limits=lim)
    assert report.diagnostics.get("incremental") is True
    assert _key(report) == _key(_full(parsed, limits=lim))
    index = load_pair_index(cache_dir, WINDOW, lim)
    assert index.budget_stop is not None
    assert index.nonsurvivor_keys is None


def test_whole_run_drops_files_deleted_since_the_index(tmp_path: Path):
    # Deleted files never reach the moved set: the splice drops every indexed
    # path missing from the parse, survivor or gated.
    cache_dir = _seed(
        tmp_path, {"a.py": _BODY, "gone.py": _BODY, "c.py": _OTHER, "tiny.py": "x = 1\n"}
    )
    (tmp_path / "gone.py").unlink()
    (tmp_path / "tiny.py").unlink()

    parsed = _parsed(tmp_path)
    report = _whole(parsed, cache_dir)
    assert report.diagnostics.get("incremental") is True
    assert not any("gone.py" in (p.file_a, p.file_b) for p in report.pairs)
    assert _key(report) == _key(_full(parsed))
    index = load_pair_index(cache_dir, WINDOW, LIMITS)
    assert "gone.py" not in index.files and "tiny.py" not in index.nonsurvivors


def test_whole_run_through_another_revisions_reader_recomputes(tmp_path: Path):
    # The index keys the working tree; a reader serving another revision must
    # not be compared against it.
    from repowise.core.analysis.health.source_reader import MappingSourceReader

    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": _BODY, "c.py": _OTHER})
    parsed = _parsed(tmp_path)
    revision = {pf.file_info.abs_path: _OTHER.encode() for pf in parsed}
    report = detect_clones(
        parsed,
        window_tokens=WINDOW,
        min_lines=MIN_LINES,
        limits=LIMITS,
        cache_dir=cache_dir,
        source_reader=MappingSourceReader(revision),
    )
    assert report.diagnostics.get("incremental") is not True
    oracle = detect_clones(
        parsed,
        window_tokens=WINDOW,
        min_lines=MIN_LINES,
        limits=LIMITS,
        source_reader=MappingSourceReader(revision),
    )
    assert _key(report) == _key(oracle)


@pytest.mark.parametrize("delete_refused", [False, True], ids=["removed", "locked"])
def test_an_index_that_could_not_be_written_is_not_spliced_from(
    tmp_path: Path, monkeypatch, delete_refused: bool
):
    """The old index predates the copy in ``b.py``; trusting it loses the pair."""
    cache_dir = _seed(tmp_path, {"a.py": _BODY, "b.py": "x = 1\n", "c.py": "y = 2\n"})

    def refused(*_args, **_kwargs):
        raise PermissionError("locked")

    real_unlink = Path.unlink

    def locked(self, *args, **kwargs):
        if delete_refused and self.name == _INDEX_FILENAME:
            refused()
        return real_unlink(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pair_index, "dump_sealed_pickle", refused)
        patch.setattr(Path, "unlink", locked)
        (tmp_path / "b.py").write_text(_BODY.replace("doit", "copied"))
        _incremental(_parsed(tmp_path), cache_dir, {"b.py"})
    assert (cache_dir / _INDEX_FILENAME).exists() is delete_refused

    (tmp_path / "c.py").write_text("y = 3\n")
    report = _incremental(_parsed(tmp_path), cache_dir, {"c.py"})
    assert report.pairs
    assert _key(report) == _key(_full(_parsed(tmp_path)))
    # The write that succeeds clears the marker.
    (tmp_path / "c.py").write_text("y = 4\n")
    report = _incremental(_parsed(tmp_path), cache_dir, {"c.py"})
    assert report.diagnostics.get("incremental") is True
