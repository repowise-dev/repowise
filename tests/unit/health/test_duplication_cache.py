"""Cached duplication runs must reproduce the uncached report exactly."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

from repowise.core.analysis.health.duplication import detect_clones
from repowise.core.analysis.health.duplication import token_cache as token_cache_mod
from repowise.core.analysis.health.duplication.detector import ClonePair
from repowise.core.analysis.health.duplication.token_cache import (
    _CACHE_FILENAME,
    DuplicationTokenCache,
)
from repowise.core.analysis.health.duplication.tokenizer import Token


def _pf(path: str, abs_path: str) -> SimpleNamespace:
    return SimpleNamespace(
        file_info=SimpleNamespace(path=path, abs_path=abs_path, language="python"), symbols=[]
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


def _setup(tmp_path: Path) -> list[SimpleNamespace]:
    (tmp_path / "a.py").write_text(_BODY)
    (tmp_path / "b.py").write_text(_BODY.replace("doit", "renamed"))
    (tmp_path / "c.py").write_text("x = 1\n")
    return [
        _pf("a.py", str(tmp_path / "a.py")),
        _pf("b.py", str(tmp_path / "b.py")),
        _pf("c.py", str(tmp_path / "c.py")),
    ]


def _report_key(report):
    return (
        sorted(
            (p.file_a, p.file_b, p.a_start_line, p.a_end_line, p.b_start_line, p.b_end_line)
            for p in report.pairs
        ),
        report.duplication_pct,
    )


def test_cached_run_equals_uncached(tmp_path: Path):
    parsed = _setup(tmp_path)
    cache_dir = tmp_path / ".repowise"

    baseline = detect_clones(parsed, window_tokens=20, min_lines=4)
    first = detect_clones(parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir)
    assert (cache_dir / _CACHE_FILENAME).exists()
    second = detect_clones(parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir)

    assert _report_key(first) == _report_key(baseline)
    assert _report_key(second) == _report_key(baseline)


def test_second_run_hits_cache_and_edit_misses(tmp_path: Path):
    parsed = _setup(tmp_path)
    cache_dir = tmp_path / ".repowise"
    detect_clones(parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir)

    cache = DuplicationTokenCache(cache_dir, 20)
    cache.load()
    import hashlib

    for pf in parsed:
        digest = "python:" + hashlib.sha256(Path(pf.file_info.abs_path).read_bytes()).hexdigest()
        assert cache.get(digest) is not None

    # Edit one file -> its hash misses; the others still hit.
    (tmp_path / "a.py").write_text(_BODY.replace("doit", "changed"))
    fresh = DuplicationTokenCache(cache_dir, 20)
    fresh.load()
    a_digest = "python:" + hashlib.sha256((tmp_path / "a.py").read_bytes()).hexdigest()
    assert fresh.get(a_digest) is None

    # And the changed-file run still produces the right pairs.
    report = detect_clones(parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir)
    assert any({p.file_a, p.file_b} == {"a.py", "b.py"} for p in report.pairs)


def _digest(tmp_path: Path) -> str:
    import hashlib

    return "python:" + hashlib.sha256((tmp_path / "a.py").read_bytes()).hexdigest()


def test_window_size_mismatch_invalidates(tmp_path: Path):
    parsed = _setup(tmp_path)
    cache_dir = tmp_path / ".repowise"
    detect_clones(parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir)

    other = DuplicationTokenCache(cache_dir, 10)
    other.load()
    assert other.entry(_digest(tmp_path)) is None


def test_corrupt_cache_degrades_to_full_run(tmp_path: Path):
    parsed = _setup(tmp_path)
    cache_dir = tmp_path / ".repowise"
    cache_dir.mkdir()
    (cache_dir / _CACHE_FILENAME).write_bytes(b"not a pickle")

    baseline = detect_clones(parsed, window_tokens=20, min_lines=4)
    report = detect_clones(parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir)
    assert _report_key(report) == _report_key(baseline)


def test_cache_shares_interned_kinds_and_can_release_memory(tmp_path: Path):
    cache = DuplicationTokenCache(tmp_path, 20)
    kinds = [bytearray(b"identifier").decode() for _ in range(2)]

    cache.put("digest", kinds, ["", ""], 1, [(1, 0, 1, 1)])
    cached = cache.get("digest")

    assert cached is not None
    cached_kinds, _, _, _ = cached
    assert cached_kinds is kinds
    assert all(kind is sys.intern(kind) for kind in kinds)

    cache.release_memory()
    assert cache.get("digest") is None
    # Releasing the owning dictionaries must not invalidate the detector's
    # reference used for collision verification.
    assert kinds == ["identifier", "identifier"]


def test_high_volume_duplication_records_are_slotted():
    token = Token("ID", 1, 1, 0, 1)
    pair = ClonePair("a.py", "b.py", 1, 2, 1, 2, 20)

    assert not hasattr(token, "__dict__")
    assert not hasattr(pair, "__dict__")


def test_changed_tokenizer_code_invalidates(tmp_path: Path, monkeypatch):
    parsed = _setup(tmp_path)
    cache_dir = tmp_path / ".repowise"
    detect_clones(parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir)

    monkeypatch.setattr(token_cache_mod, "tokenizer_fingerprint", lambda: "edited tokenizer")
    other = DuplicationTokenCache(cache_dir, 20)
    other.load()
    assert other.entry(_digest(tmp_path)) is None


def test_an_analyzer_bump_keeps_tokens_and_re_derives_pairs(tmp_path: Path, monkeypatch):
    # The token streams depend only on the tokenizer, so they survive the bump;
    # the persisted pairs depend on the verifier, which the stamp stands for.
    from repowise.core.analysis.health import version

    parsed = _setup(tmp_path)
    cache_dir = tmp_path / ".repowise"
    baseline = detect_clones(parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir)

    monkeypatch.setattr(version, "HEALTH_ANALYZER_VERSION", version.HEALTH_ANALYZER_VERSION + 1)
    misses: list[int] = []
    real_save = DuplicationTokenCache.save

    def recording_save(self):
        misses.append(self.misses)
        real_save(self)

    monkeypatch.setattr(DuplicationTokenCache, "save", recording_save)
    report = detect_clones(
        parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir, changed_files=["c.py"]
    )

    assert "incremental" not in report.diagnostics
    assert misses == [0]
    assert _report_key(report) == _report_key(baseline)


def test_a_file_whose_grammar_failed_is_not_cached(tmp_path: Path, monkeypatch):
    import hashlib

    from repowise.core.ingestion.parser import grammars

    parsed = _setup(tmp_path)
    cache_dir = tmp_path / ".repowise"
    monkeypatch.setitem(grammars._GRAMMAR_FAILURES, "python", "not installed")
    detect_clones(parsed, window_tokens=20, min_lines=4, cache_dir=cache_dir)

    cache = DuplicationTokenCache(cache_dir, 20)
    cache.load()
    digest = "python:" + hashlib.sha256((tmp_path / "a.py").read_bytes()).hexdigest()
    assert cache.get(digest) is None
