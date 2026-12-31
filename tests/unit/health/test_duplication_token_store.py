"""An update reads only the cached files its changed windows can pair with.

Every check compares with a from-scratch run of the same tree: the report, the
persisted pair state and the token entries. A base file that does not verify
must end in the full pipeline, not in a splice that quietly misses a clone.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.analysis.health.duplication import token_cache as token_cache_mod
from repowise.core.analysis.health.duplication.limits import DuplicationLimits
from repowise.core.analysis.health.duplication.pair_index import load_pair_index
from repowise.core.analysis.health.duplication.token_cache import (
    _CACHE_FILENAME,
    DuplicationTokenCache,
)
from repowise.core.analysis.health.duplication.token_store import TokenBase
from repowise.core.cache_seal import seal

from .test_duplication_incremental import (
    _BODY,
    _OTHER,
    LIMITS,
    WINDOW,
    _full,
    _incremental,
    _key,
    _parsed,
    _seed,
)

# Shares windows with ``_BODY`` without sharing its bytes.
_COPY = _BODY.replace("doit", "copied")
_FILES = {"a.py": _BODY, "b.py": _COPY, "c.py": _OTHER}


# No window in common with ``_BODY``.
_FAR = "while queue.pop().ready(timeout=None):\n    yield await self.flush(*batch[1:], **options)\n" * 4


def _digest(path: Path) -> str:
    return "python:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _cache(cache_dir: Path) -> DuplicationTokenCache:
    cache = DuplicationTokenCache(cache_dir, WINDOW)
    cache.load()
    return cache


def _state(cache_dir: Path, limits: DuplicationLimits):
    """Everything a run leaves behind, free of path ids and row order."""
    index = load_pair_index(cache_dir, WINDOW, limits)
    named = {
        name: {
            (index.paths[a], index.paths[b]): sorted(rows)
            for (a, b), rows in getattr(index, name).items()
        }
        for name in ("pairs", "merged")
    }
    cache = _cache(cache_dir)
    keys = set(cache._entries)
    if cache._base is not None:
        keys |= set(cache._base.records) - cache._delta_shape[1]
    entries = {key: cache.entry(key) for key in keys}
    cache.close()
    return (
        named,
        index.files,
        index.nonsurvivors,
        index.total_windows,
        index.budget_stop,
        index.unread,
        entries,
    )


def _update_matches_fresh(
    tmp_path: Path, cache_dir: Path, changed: set[str], limits: DuplicationLimits = LIMITS
):
    parsed = _parsed(tmp_path)
    report = _incremental(parsed, cache_dir, changed, limits=limits)
    oracle_dir = tmp_path / ".oracle"
    for stale in oracle_dir.glob("*"):
        stale.unlink()
    oracle = _incremental(parsed, oracle_dir, changed, limits=limits)
    assert "incremental" not in oracle.diagnostics
    assert _key(report) == _key(oracle) == _key(_full(parsed, limits=limits))
    assert _state(cache_dir, limits) == _state(oracle_dir, limits)
    return report


def test_an_update_reads_only_the_files_that_share_a_window(tmp_path: Path, monkeypatch):
    cache_dir = _seed(tmp_path, {**_FILES, "c.py": _FAR, "d.py": _FAR.replace("flush", "drain")})
    monkeypatch.setattr(token_cache_mod, "_COMPACT_SHARE", 10.0)  # no rewrite copies blocks
    read: list[str] = []
    real_packed = TokenBase.packed

    def recording(self, key):
        read.append(key)
        return real_packed(self, key)

    monkeypatch.setattr(TokenBase, "packed", recording)
    (tmp_path / "e.py").write_text(_BODY.replace("doit", "third"))
    report = _incremental(_parsed(tmp_path), cache_dir, {"e.py"})

    assert report.diagnostics.get("incremental") is True
    assert set(read) == {_digest(tmp_path / "a.py"), _digest(tmp_path / "b.py")}
    assert _key(report) == _key(_full(_parsed(tmp_path)))


@pytest.mark.parametrize("share", [0.0, 100.0], ids=["rewrite", "delta"])
def test_chained_updates_match_a_fresh_run(tmp_path: Path, monkeypatch, share: float):
    """Add, edit, rename, delete, and a bucket crossing the degenerate cap both ways."""
    monkeypatch.setattr(token_cache_mod, "_COMPACT_SHARE", share)
    limits = DuplicationLimits(time_budget_secs=0, max_bucket_windows=3)
    cache_dir = _seed(tmp_path, _FILES, limits=limits)
    (tmp_path / "d.py").write_text(_BODY.replace("doit", "added"))
    _update_matches_fresh(tmp_path, cache_dir, {"d.py"}, limits)
    # A fourth copy drops the shared buckets; removing it brings them back.
    (tmp_path / "e.py").write_text(_BODY.replace("doit", "fourth"))
    report = _update_matches_fresh(tmp_path, cache_dir, {"e.py"}, limits)
    assert report.diagnostics["degenerate_buckets"] > 0
    (tmp_path / "e.py").unlink()
    _update_matches_fresh(tmp_path, cache_dir, set(), limits)
    (tmp_path / "a.py").write_text(_OTHER.replace("other", "edited"))
    _update_matches_fresh(tmp_path, cache_dir, {"a.py"}, limits)
    (tmp_path / "b.py").rename(tmp_path / "r.py")
    _update_matches_fresh(tmp_path, cache_dir, {"r.py"}, limits)
    (tmp_path / "d.py").unlink()
    report = _update_matches_fresh(tmp_path, cache_dir, set(), limits)
    assert report.diagnostics.get("incremental") is True


def test_files_crossing_the_window_budget_match_a_fresh_run(tmp_path: Path):
    files = {"a.py": _BODY, "b.py": _COPY, "c.py": _BODY.replace("doit", "last")}
    for rel, body in files.items():
        (tmp_path / rel).write_text(body)
    probe = _full(_parsed(tmp_path)).diagnostics["total_windows"]
    limits = DuplicationLimits(time_budget_secs=0, max_total_windows=probe - 1)
    cache_dir = _seed(tmp_path, files, limits=limits)
    assert load_pair_index(cache_dir, WINDOW, limits).budget_stop == "c.py"

    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))
    _update_matches_fresh(tmp_path, cache_dir, {"a.py"}, limits)
    # The prefix shrinks and the stop file enters, then it leaves again.
    (tmp_path / "a.py").write_text("x = 1\n")
    _update_matches_fresh(tmp_path, cache_dir, {"a.py"}, limits)
    assert load_pair_index(cache_dir, WINDOW, limits).budget_stop is None
    (tmp_path / "a.py").write_text(_BODY)
    _update_matches_fresh(tmp_path, cache_dir, {"a.py"}, limits)
    assert load_pair_index(cache_dir, WINDOW, limits).budget_stop == "c.py"


def _flip(path: Path, offset: int) -> None:
    raw = bytearray(path.read_bytes())
    raw[offset] ^= 0xFF
    path.write_bytes(bytes(raw))


def _record(cache_dir: Path, key: str):
    cache = _cache(cache_dir)
    cache.close()
    return cache._base.records[key]


def _damage_block(cache_dir: Path, tmp_path: Path) -> None:
    _first, _count, offset, length, _sha, _nloc = _record(cache_dir, _digest(tmp_path / "b.py"))
    _flip(cache_dir / _CACHE_FILENAME, offset + length // 2)


def _damage_hashes(cache_dir: Path, tmp_path: Path) -> None:
    """Zero the partner's window hashes: unchecked, it is never read and its clone is missed."""
    cache = _cache(cache_dir)
    cache.close()
    records = cache._base.records
    hashes_at = max(offset + length for _f, _c, offset, length, _sha, _n in records.values())
    first, count, *_ = records[_digest(tmp_path / "b.py")]
    path = cache_dir / _CACHE_FILENAME
    raw = bytearray(path.read_bytes())
    raw[hashes_at + 8 * first : hashes_at + 8 * (first + count)] = bytes(8 * count)
    path.write_bytes(bytes(raw))


def _truncate(cache_dir: Path, _tmp_path: Path) -> None:
    path = cache_dir / _CACHE_FILENAME
    path.write_bytes(path.read_bytes()[:-20])


def _garbage(cache_dir: Path, _tmp_path: Path) -> None:
    (cache_dir / _CACHE_FILENAME).write_bytes(b"not a token cache")


def _foreign(cache_dir: Path, _tmp_path: Path) -> None:
    """A header sealed for another cache file."""
    path = cache_dir / _CACHE_FILENAME
    raw = path.read_bytes()
    header_at = int.from_bytes(raw[5:13], "little")
    path.write_bytes(raw[:header_at] + seal(raw[header_at + 37 :], domain="another.pkl"))


@pytest.mark.parametrize("missing", ["file", "entry"])
def test_a_token_cache_that_lost_entries_runs_the_full_pipeline(tmp_path: Path, missing: str):
    """The pair state names files the cache no longer holds."""
    cache_dir = _seed(tmp_path, _FILES)
    if missing == "file":
        (cache_dir / _CACHE_FILENAME).unlink()
    else:
        cache = _cache(cache_dir)
        for name in ("a.py", "c.py"):
            cache.retain(_digest(tmp_path / name))
        cache.save()
        assert _cache(cache_dir).entry(_digest(tmp_path / "b.py")) is None
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))

    report = _update_matches_fresh(tmp_path, cache_dir, {"a.py"})
    assert "incremental" not in report.diagnostics


@pytest.mark.parametrize(
    "damage", [_damage_block, _damage_hashes, _truncate, _garbage, _foreign]
)
def test_a_damaged_base_runs_the_full_pipeline_and_is_rewritten(tmp_path: Path, damage):
    cache_dir = _seed(tmp_path, _FILES)
    damage(cache_dir, tmp_path)
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))

    report = _update_matches_fresh(tmp_path, cache_dir, {"a.py"})
    assert "incremental" not in report.diagnostics
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "again"))
    report = _update_matches_fresh(tmp_path, cache_dir, {"a.py"})
    assert report.diagnostics.get("incremental") is True


def test_a_save_over_another_writers_base_never_drops_entries(tmp_path: Path, monkeypatch):
    """Offsets of the loaded base do not fit the replacement: nothing is published."""
    cache_dir = _seed(tmp_path, _FILES)
    stale = _cache(cache_dir)
    other = _cache(cache_dir)
    monkeypatch.setattr(token_cache_mod, "_COMPACT_SHARE", 0.0)
    other.put("first", ["ID"] * 30, [""] * 30, 1, [(7, 0, 1, 1)])
    for name in _FILES:
        other.retain(_digest(tmp_path / name))
    other.save()
    published = (cache_dir / _CACHE_FILENAME).read_bytes()

    for name in _FILES:
        stale.retain(_digest(tmp_path / name))
    stale.put("second", ["ID"], [""], 1, [])
    stale.save()

    assert (cache_dir / _CACHE_FILENAME).read_bytes() == published
    assert not list(cache_dir.glob("*.pkltmp"))


def test_a_rename_to_another_language_reads_the_bytes_again(tmp_path: Path):
    """``//`` starts a comment in JavaScript and divides in Python, so the
    cached stream of the old name must not serve the new one."""

    def parsed() -> list[SimpleNamespace]:
        languages = {".js": "javascript", ".py": "python"}
        return [
            SimpleNamespace(
                file_info=SimpleNamespace(
                    path=p.name, abs_path=str(p), language=languages[p.suffix]
                ),
                symbols=[],
            )
            for p in sorted(tmp_path.glob("[ab].*"))
        ]

    body = "".join(f"value_{i} = source_{i} // divisor + offset_{i}\n" for i in range(8))
    cache_dir = tmp_path / ".repowise"
    (tmp_path / "a.js").write_text(body)
    _incremental(parsed(), cache_dir, set())
    (tmp_path / "a.js").rename(tmp_path / "a.py")
    (tmp_path / "b.py").write_text(body.replace(" + ", "  +  "))

    report = _incremental(parsed(), cache_dir, {"a.py", "b.py"})
    assert report.pairs
    assert _key(report) == _key(_full(parsed()))


def test_a_damaged_block_is_rewritten_once_not_carried_in_the_delta(tmp_path: Path, monkeypatch):
    """A delta write would heal it only until the next one, the base still listing it."""
    monkeypatch.setattr(token_cache_mod, "_COMPACT_SHARE", 10.0)
    cache_dir = _seed(tmp_path, {**_FILES, "c.py": _FAR})
    _damage_block(cache_dir, tmp_path)
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))
    assert "incremental" not in _update_matches_fresh(tmp_path, cache_dir, {"a.py"}).diagnostics
    (tmp_path / "c.py").write_text(_FAR.replace("flush", "drain"))
    _update_matches_fresh(tmp_path, cache_dir, {"c.py"})
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "again"))
    report = _update_matches_fresh(tmp_path, cache_dir, {"a.py"})
    assert report.diagnostics.get("incremental") is True


def test_a_damaged_block_nothing_reads_does_not_stop_the_rewrite(tmp_path: Path, monkeypatch):
    """``c.py`` shares no window, so only the rewrite meets its damaged block."""
    monkeypatch.setattr(token_cache_mod, "_COMPACT_SHARE", 0.0)
    cache_dir = _seed(tmp_path, {**_FILES, "c.py": _FAR})
    _first, _count, offset, length, _sha, _nloc = _record(cache_dir, _digest(tmp_path / "c.py"))
    _flip(cache_dir / _CACHE_FILENAME, offset + length // 2)
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))

    assert _incremental(_parsed(tmp_path), cache_dir, {"a.py"}).diagnostics.get("incremental")
    records = _cache(cache_dir)._base.records
    assert _digest(tmp_path / "a.py") in records
    assert _digest(tmp_path / "c.py") not in records
    # The next update finds it missing, reads it again, and splices after that.
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "again"))
    assert "incremental" not in _update_matches_fresh(tmp_path, cache_dir, {"a.py"}).diagnostics
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "third"))
    report = _update_matches_fresh(tmp_path, cache_dir, {"a.py"})
    assert report.diagnostics.get("incremental") is True


@pytest.mark.parametrize("meanwhile", ["replaced", "unreadable"])
def test_a_base_lost_before_the_rewrite_copies_it_costs_only_the_save(
    tmp_path: Path, monkeypatch, meanwhile: str
):
    """The update succeeds and writes nothing over the file. The next one finds no
    entry for the last ``a.py``, scans in full, and the one after splices."""
    monkeypatch.setattr(token_cache_mod, "_COMPACT_SHARE", 0.0)
    cache_dir = _seed(tmp_path, {**_FILES, "c.py": _FAR})
    base = cache_dir / _CACHE_FILENAME
    other = _cache(cache_dir)
    # Theirs goes first, so every offset this cache holds is wrong in their file.
    other.put("theirs", ["ID"] * 30, [""] * 30, 1, [(7, 0, 1, 1)])
    for name in [*_FILES, "c.py"]:
        other.retain(_digest(tmp_path / name))
    write, path_open = token_cache_mod.write_base, Path.open
    left: list[bytes] = []

    def interrupted(*args, before_replace, **kwargs):
        before_replace()  # this cache's handle, so the next copy reopens the file
        monkeypatch.setattr(token_cache_mod, "write_base", write)
        if meanwhile == "replaced":
            other.save()
        left.append(base.read_bytes())

        def refuse(self, *a, **k):
            if self == base:
                raise PermissionError(self)
            return path_open(self, *a, **k)

        with monkeypatch.context() as patch:
            if meanwhile == "unreadable":
                patch.setattr(Path, "open", refuse)
            return write(*args, before_replace=before_replace, **kwargs)

    monkeypatch.setattr(token_cache_mod, "write_base", interrupted)
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))
    report = _incremental(_parsed(tmp_path), cache_dir, {"a.py"})

    assert _key(report) == _key(_full(_parsed(tmp_path)))
    assert base.read_bytes() == left[0]
    assert not list(cache_dir.glob("*.pkltmp"))
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "again"))
    assert "incremental" not in _update_matches_fresh(tmp_path, cache_dir, {"a.py"}).diagnostics
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "third"))
    assert _update_matches_fresh(tmp_path, cache_dir, {"a.py"}).diagnostics.get("incremental")


def test_a_saved_base_reads_back_equal(tmp_path: Path):
    """The writer's own reader and a fresh load agree, and only the base is left."""
    entries = {
        "a": (["ID", "ID"], ["x", "y"], 2, [(2**63, 0, 1, 1), (5, 1, 1, 2)]),
        "short": (["ID"], [""], 1, []),
        "b": (["ID"], ["z"], 1, [(5, 0, 3, 3)]),
    }
    cache = _cache(tmp_path)
    for key, entry in entries.items():
        cache.put(key, *entry)
    cache.save()
    reread = _cache(tmp_path)

    shared = cache._base.sharing(entries, {2**63})
    assert shared == reread._base.sharing(entries, {2**63})
    assert shared == {"a": (2, True), "short": (1, False), "b": (1, False)}
    assert {key: reread.entry(key) for key in entries} == entries
    assert [p.name for p in tmp_path.iterdir()] == [_CACHE_FILENAME]
    reread.close()


@pytest.mark.parametrize("meanwhile", ["removed", "replaced"])
def test_a_writers_reader_that_lost_its_file_reports_damage(tmp_path: Path, meanwhile: str):
    """It loads the window hashes on first use, so the file can be gone by then."""
    cache = _cache(tmp_path)
    cache.put("a", ["ID"], ["x"], 1, [(5, 0, 1, 1)])
    cache.save()
    if meanwhile == "removed":
        (tmp_path / _CACHE_FILENAME).unlink()
    else:
        other = _cache(tmp_path)
        other.put("b", ["ID"] * 40, ["y"] * 40, 1, [(7, 0, 1, 1)])
        other.save()

    assert cache._base.packed("a") is None
    assert cache._base.damaged
    cache.close()


@pytest.mark.parametrize("changed", ["version", "tokenizer"])
def test_a_base_of_another_version_runs_the_full_pipeline(
    tmp_path: Path, monkeypatch, changed: str
):
    cache_dir = _seed(tmp_path, _FILES)
    if changed == "version":
        monkeypatch.setattr(token_cache_mod, "_CACHE_VERSION", 99)
    else:
        monkeypatch.setattr(token_cache_mod, "tokenizer_fingerprint", lambda: "edited")
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "edited"))

    report = _update_matches_fresh(tmp_path, cache_dir, {"a.py"})
    assert "incremental" not in report.diagnostics
