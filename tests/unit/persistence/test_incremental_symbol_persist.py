"""Incremental updates must refresh ``wiki_symbols`` for changed files.

The incremental update path re-parses changed files but historically never
persisted their symbols, so symbol start/end bounds fossilized at the last
full index. The get_answer hydrator then read signatures/bodies from the live
file at those stale bounds and served garbled text. These tests drive the real
parser over a file whose symbol moves (lines inserted above it) and assert the
persisted bounds and ``updated_at`` follow, that a symbol deleted from a
still-existing file is pruned, and that unchanged files are left alone.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from repowise.core.ingestion import ASTParser, FileTraverser
from repowise.core.persistence.models import WikiSymbol
from repowise.core.pipeline.persist import persist_incremental_symbols
from tests.unit.persistence.helpers import insert_repo


def _parse(repo_dir: Path) -> list:
    """Parse every file under *repo_dir* into ParsedFile objects."""
    traverser = FileTraverser(repo_dir)
    parser = ASTParser()
    return [parser.parse_file(fi, Path(fi.abs_path).read_bytes()) for fi in traverser.traverse()]


async def _symbol_row(session, repo_id: str, symbol_id: str) -> WikiSymbol | None:
    return (
        await session.execute(
            select(WikiSymbol).where(
                WikiSymbol.repository_id == repo_id,
                WikiSymbol.symbol_id == symbol_id,
            )
        )
    ).scalar_one_or_none()


async def test_incremental_update_refreshes_moved_symbol(async_session, tmp_path):
    repo = await insert_repo(async_session)

    # v1: foo near the top, bar below it.
    (tmp_path / "m.py").write_text(
        "import os\n\n\ndef foo():\n    return 1\n\n\ndef bar():\n    return 2\n"
    )
    parsed_v1 = _parse(tmp_path)
    await persist_incremental_symbols(async_session, repo.id, parsed_v1, ["m.py"])
    await async_session.commit()

    foo_v1 = await _symbol_row(async_session, repo.id, "m.py::foo")
    assert foo_v1 is not None
    v1_start = foo_v1.start_line
    assert await _symbol_row(async_session, repo.id, "m.py::bar") is not None

    # Backdate updated_at so the refresh is detectable as a real re-write.
    old_ts = datetime.now(UTC) - timedelta(days=7)
    foo_v1.updated_at = old_ts
    await async_session.commit()

    # v2: five blank lines inserted above the code moves foo down; bar removed.
    (tmp_path / "m.py").write_text("import os\n" + "\n" * 5 + "\n\ndef foo():\n    return 1\n")
    parsed_v2 = _parse(tmp_path)
    from repowise.core.persistence.crud import reconcile_symbols_for_files

    # Sanity: the fresh parse really moved foo before we assert the DB followed.
    v2_foo = next(s for pf in parsed_v2 for s in pf.symbols if s.name == "foo")
    assert v2_foo.start_line > v1_start

    await persist_incremental_symbols(async_session, repo.id, parsed_v2, ["m.py"])
    await async_session.commit()

    foo_v2 = await _symbol_row(async_session, repo.id, "m.py::foo")
    assert foo_v2.start_line == v2_foo.start_line
    assert foo_v2.start_line > v1_start
    assert foo_v2.updated_at > old_ts
    # bar was deleted from a still-existing file, so its row must be pruned.
    assert await _symbol_row(async_session, repo.id, "m.py::bar") is None

    # reconcile returns the prune count directly for the changed-file scope.
    _reparse = _parse(tmp_path)
    syms = [s for pf in _reparse for s in pf.symbols]
    for s in syms:
        s.file_path = "m.py"
    pruned = await reconcile_symbols_for_files(async_session, repo.id, ["m.py"], syms)
    assert pruned == 0  # nothing new to prune on a no-op re-run


async def test_incremental_update_leaves_unchanged_files_untouched(async_session, tmp_path):
    """Only files in the changed set are re-written; others keep their rows."""
    repo = await insert_repo(async_session)

    # Seed an unchanged file's symbol directly with an old timestamp.
    old_ts = datetime.now(UTC) - timedelta(days=30)
    async_session.add(
        WikiSymbol(
            repository_id=repo.id,
            file_path="other.py",
            symbol_id="other.py::helper",
            name="helper",
            qualified_name="helper",
            kind="function",
            start_line=10,
            end_line=12,
            updated_at=old_ts,
        )
    )
    await async_session.commit()

    (tmp_path / "m.py").write_text("def foo():\n    return 1\n")
    parsed = _parse(tmp_path)
    # changed set names only m.py, even though other.py exists in the DB.
    await persist_incremental_symbols(async_session, repo.id, parsed, ["m.py"])
    await async_session.commit()

    other = await _symbol_row(async_session, repo.id, "other.py::helper")
    assert other is not None
    # SQLite drops tzinfo on read; compare against the naive UTC wall clock.
    assert other.updated_at.replace(tzinfo=None) == old_ts.replace(tzinfo=None)
    assert other.start_line == 10  # untouched by the scoped refresh


async def test_unchanged_files_keep_their_measured_complexity(async_session, tmp_path):
    """An update measures complexity on changed files only; the rest keep the stored value.

    Left at the parser default, a symbol write widened to every file stored the
    default over every measured value, and the spotlight sweep ranked the parse
    unlike init did.
    """
    from repowise.core.pipeline.persist import restore_stored_complexity

    repo = await insert_repo(async_session)
    (tmp_path / "a.py").write_text("def foo():\n    return 1\n")
    (tmp_path / "b.py").write_text("def bar():\n    return 2\n")
    measured = _parse(tmp_path)
    for pf in measured:
        for sym in pf.symbols:
            sym.complexity_estimate = 7
    await persist_incremental_symbols(async_session, repo.id, measured, ["a.py", "b.py"])
    await async_session.commit()

    # The next update re-parses both (parser defaults) and measures only b.py.
    fresh = _parse(tmp_path)
    for sym in next(pf for pf in fresh if pf.file_info.path == "b.py").symbols:
        sym.complexity_estimate = 3
    await restore_stored_complexity(async_session, repo.id, fresh, ["b.py"])
    await persist_incremental_symbols(async_session, repo.id, fresh, ["a.py", "b.py"])
    await async_session.commit()

    assert (await _symbol_row(async_session, repo.id, "a.py::foo")).complexity_estimate == 7
    assert (await _symbol_row(async_session, repo.id, "b.py::bar")).complexity_estimate == 3


def test_an_id_two_functions_share_is_measured_not_given_one_value(tmp_path, monkeypatch):
    """The store has one complexity for the id; a file that cannot be read still gets it."""
    from repowise.core.analysis.health import HealthAnalyzer
    from repowise.core.pipeline.persist import apply_stored_complexity

    branchy = "def foo(x):\n    if x:\n        return 1\n    return 2\n"
    (tmp_path / "a.py").write_text(f"{branchy}\n\ndef foo(x):\n    return x\n")
    (tmp_path / "b.py").write_text("def bar():\n    return 2\n")
    stored = {"a.py::foo": 9, "b.py::bar": 7}

    def _values(parsed) -> dict[str, list[int]]:
        return {pf.file_info.path: [s.complexity_estimate for s in pf.symbols] for pf in parsed}

    parsed = _parse(tmp_path)
    apply_stored_complexity(parsed, stored, repo_path=tmp_path)
    assert _values(parsed) == {"a.py": [2, 1], "b.py": [7]}

    def _broken(*_args, **_kwargs):
        raise OSError("no walk")

    monkeypatch.setattr(HealthAnalyzer, "measure_complexity", _broken)
    parsed = _parse(tmp_path)
    apply_stored_complexity(parsed, stored, repo_path=tmp_path)
    assert _values(parsed) == {"a.py": [9, 9], "b.py": [7]}


async def test_full_reindex_prunes_removed_symbols_and_preserves_unparsed_files(
    async_session, tmp_path
):
    """Full re-index drops removed symbols in parsed files without touching unparsed files."""
    from types import SimpleNamespace

    from repowise.core.ingestion import GraphBuilder
    from repowise.core.pipeline.persist import persist_ingestion, prune_absent_symbol_rows

    repo = await insert_repo(async_session, local_path=str(tmp_path), name="target")
    other = await insert_repo(async_session, local_path=str(tmp_path / "other"), name="other")
    (tmp_path / "a.hpp").write_text("struct Old {};\nstruct Keep {};\n")
    (tmp_path / "b.hpp").write_text("struct Stay {};\n")

    def _view(parsed):
        gb = GraphBuilder(tmp_path)
        for pf in parsed:
            gb.add_file(pf)
        gb.build()
        return SimpleNamespace(
            parsed_files=parsed,
            graph_builder=gb,
            external_systems=[],
            execution_flow_report=None,
            source_map={},
        )

    parsed_v1 = _parse(tmp_path)
    for rid in (repo.id, other.id):
        await persist_ingestion(_view(parsed_v1), async_session, rid)
    await async_session.commit()

    (tmp_path / "a.hpp").write_text("struct Keep {};\n")
    await persist_ingestion(_view(_parse(tmp_path)), async_session, repo.id)
    await async_session.commit()
    assert await _symbol_row(async_session, repo.id, "a.hpp::Old") is None
    assert await _symbol_row(async_session, repo.id, "a.hpp::Keep") is not None
    assert await _symbol_row(async_session, repo.id, "b.hpp::Stay") is not None
    assert await _symbol_row(async_session, other.id, "a.hpp::Old") is not None

    (tmp_path / "a.hpp").write_text("// empty\n")
    only_a = [pf for pf in _parse(tmp_path) if pf.file_info.path == "a.hpp"]
    await persist_ingestion(_view(only_a), async_session, repo.id)
    await async_session.commit()
    assert await _symbol_row(async_session, repo.id, "a.hpp::Keep") is None
    assert await _symbol_row(async_session, repo.id, "b.hpp::Stay") is not None

    # A grammar-missing placeholder must not wipe stored symbols for that file.
    missing_b = [pf for pf in _parse(tmp_path) if pf.file_info.path == "b.hpp"]
    missing_b[0].symbols = []
    missing_b[0].grammar_missing = True
    await persist_ingestion(_view(missing_b), async_session, repo.id)
    await async_session.commit()
    assert await _symbol_row(async_session, repo.id, "b.hpp::Stay") is not None
    assert await prune_absent_symbol_rows(async_session, repo.id, set(), set()) == 0
