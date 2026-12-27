"""The kept mock readings: a run over them masks exactly what a cold run does."""

from __future__ import annotations

import pytest

from repowise.core.analysis.test_reach import mocks, replaced_files
from repowise.core.analysis.test_reach.db import _masks_from_texts
from repowise.core.analysis.test_reach.mock_facts import _CACHE_FILENAME, MockFacts
from repowise.core.cache_seal import reset_key_cache_for_tests

_PATCH = 'from unittest.mock import patch\npatch("app.{}")\n'
_JS = 'import {{ vi }} from "vitest";\nvi.mock("../src/{}", () => ({{ load: vi.fn() }}));\n'
_JAVA = """
package com.acme;
import org.mockito.Mock;
class OrderTest {{ @Mock {} dep; }}
"""
_FILES = {
    "app/__init__.py",
    "app/a.py",
    "app/b.py",
    "src/a.ts",
    "src/b.ts",
    "java/com/acme/A.java",
    "java/com/acme/B.java",
}


def _texts(name: str) -> dict[str, str]:
    return {
        "tests/test_x.py": _PATCH.format(name),
        "tests/x.test.ts": _JS.format(name),
        "javatest/com/acme/OrderTest.java": _JAVA.format(name.upper()),
    }


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("REPOWISE_CACHE_HMAC_KEY", "ab" * 32)
    reset_key_cache_for_tests()
    yield
    reset_key_cache_for_tests()


def _run(texts, cache_dir, files=_FILES):
    facts = MockFacts(cache_dir)
    masks = replaced_files(texts, files, facts)
    facts.save()
    return masks


def test_warm_run_equals_cold_run_and_reads_no_file_again(tmp_path, monkeypatch) -> None:
    cold = replaced_files(_texts("a"), _FILES)
    assert len(cold) == 3
    assert _run(_texts("a"), tmp_path) == cold

    def unexpected(path, text):
        raise AssertionError(f"read again: {path}")

    for reader in ("replaced_modules", "replaced_specifiers", "java_mocks"):
        monkeypatch.setattr(mocks, reader, unexpected)
    assert _run(_texts("a"), tmp_path) == cold


def test_an_edited_test_is_read_again(tmp_path) -> None:
    _run(_texts("a"), tmp_path)
    assert _run(_texts("b"), tmp_path) == replaced_files(_texts("b"), _FILES)


def test_the_repository_files_are_never_kept(tmp_path) -> None:
    _run(_texts("a"), tmp_path)
    left = _FILES - {"app/a.py", "src/a.ts", "java/com/acme/A.java"}
    assert _run(_texts("a"), tmp_path, left) == {}


def test_a_deleted_test_leaves_the_store(tmp_path) -> None:
    _run(_texts("a"), tmp_path)
    left = _texts("a")
    del left["tests/x.test.ts"]
    assert _run(left, tmp_path) == replaced_files(left, _FILES)

    kept = MockFacts(tmp_path)
    reads: list[str] = []
    for path, text in _texts("a").items():
        kept.read(path, text, lambda path, _text: reads.append(path))
    assert reads == ["tests/x.test.ts"]


@pytest.mark.parametrize("path", sorted(_texts("a")))
def test_a_test_that_could_not_be_parsed_is_read_by_the_next_run(
    tmp_path, monkeypatch, path
) -> None:
    def no_memory(*_args, **_kwargs):
        raise MemoryError

    with monkeypatch.context() as patch:
        patch.setattr("ast.parse", no_memory)
        patch.setattr("tree_sitter.Parser", no_memory)
        assert _run({path: _texts("a")[path]}, tmp_path) == {}
    assert path in _run({path: _texts("a")[path]}, tmp_path)


def test_a_file_named_by_its_extension_alone_keeps_its_language(tmp_path) -> None:
    text = _PATCH.format("a")
    texts = {"t/.java": text, "t/.py": text}
    assert _run(texts, tmp_path) == replaced_files(texts, _FILES) == {"t/.py": {"app/a.py"}}


def test_a_missing_grammar_is_not_kept(tmp_path, monkeypatch) -> None:
    texts = {k: v for k, v in _texts("a").items() if not k.endswith(".py")}
    with monkeypatch.context() as patch:
        patch.setattr("repowise.core.ingestion.parser._get_language", lambda _tag: None)
        assert _run(texts, tmp_path) == {}
    assert _run(texts, tmp_path) == replaced_files(texts, _FILES)


def test_the_last_test_leaves_the_store(tmp_path) -> None:
    _run(_texts("a"), tmp_path)
    assert _run({}, tmp_path) == {}
    assert not MockFacts(tmp_path)._stored


def test_a_failed_write_never_costs_the_masks(tmp_path, monkeypatch) -> None:
    def read_only(*_args, **_kwargs):
        raise PermissionError("read-only folder")

    monkeypatch.setattr("repowise.core.cache_seal.make_temp_file", read_only)
    masks = _masks_from_texts(tmp_path, _texts("a"), _FILES)
    assert masks == replaced_files(_texts("a"), _FILES)
    assert not list(tmp_path.iterdir())


def test_nothing_is_written_without_a_store(tmp_path) -> None:
    missing = tmp_path / ".repowise"
    assert _run(_texts("a"), missing) == replaced_files(_texts("a"), _FILES)
    assert not missing.exists()
    _run(_texts("a"), tmp_path)
    assert (tmp_path / _CACHE_FILENAME).is_file()
