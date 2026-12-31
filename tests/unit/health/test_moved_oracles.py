"""Which tests an update judges again when a helper that asserts for them can have moved.

On a real parse, graph and walk: what decides is the calls between the files.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.analysis.health import HealthAnalyzer
from repowise.core.analysis.health.file_evaluator import _RunConfig
from repowise.core.analysis.health.neighbours import (
    OracleMoves,
    StoredFile,
    StoredSignals,
    _walk_with_oracles,
)
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

_HELPERS, _STEPS = "tests/helpers.py", "tests/steps.py"
_NEAR, _FAR, _BOTH = "tests/test_near.py", "tests/test_far.py", "tests/test_both.py"
_SILENT, _ALONE = "tests/test_silent.py", "tests/test_alone.py"
_FILES = {
    "tests/__init__.py": "",
    _HELPERS: "def check(value):\n    assert value == 1\n\n\ndef note(value):\n    return value\n",
    _STEPS: "from tests.helpers import check\n\n\ndef step(value):\n    check(value)\n",
    _NEAR: "from tests.helpers import check\n\n\ndef test_near():\n    check(1)\n",
    _FAR: "from tests.steps import step\n\n\ndef test_far():\n    step(1)\n",
    _BOTH: "from tests.helpers import check, note\n\n\ndef test_both():\n    check(note(1))\n",
    _SILENT: "from tests.helpers import note\n\n\ndef test_silent():\n    note(1)\n",
    _ALONE: "def test_alone():\n    assert 1\n",
}
_CALL = {"edge_type": "calls", "resolution_origin": "import_scoped"}


@pytest.fixture
def analyzer(tmp_path: Path) -> HealthAnalyzer:
    for rel, text in _FILES.items():
        (tmp_path / rel).parent.mkdir(exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    parser, builder, parsed = ASTParser(), GraphBuilder(), []
    for info in FileTraverser(tmp_path).traverse():
        parsed.append(parser.parse_file(info, Path(info.abs_path).read_bytes()))
        builder.add_file(parsed[-1])
    builder.build()
    return HealthAnalyzer(builder.graph(), {}, parsed)


def _judged(
    analyzer: HealthAnalyzer, moves: OracleMoves | None, with_finding: set[str] = frozenset()
) -> dict:
    files = {path: StoredFile(False, silent_test=path in with_finding) for path in _FILES}
    return _walk_with_oracles(
        analyzer, _RunConfig.read(None), StoredSignals(files, oracle_moves=moves)
    )


_EDITED = OracleMoves(tests=frozenset(_FILES), edited=frozenset({_HELPERS}))


@pytest.mark.parametrize(
    ("moves", "with_finding", "judged"),
    [
        pytest.param(_EDITED, {_SILENT}, {_BOTH, _SILENT}, id="a-silent-helper-can-start-one"),
        pytest.param(
            _EDITED, {_SILENT, _FAR}, {_BOTH, _SILENT, _FAR}, id="an-asserting-one-can-end-one"
        ),
        pytest.param(OracleMoves(tests=frozenset(_FILES)), {_SILENT}, set(), id="nothing-moved"),
        pytest.param(
            OracleMoves(
                edges=((f"{_STEPS}::step", f"{_HELPERS}::gone", _CALL, None),),
                tests=frozenset(_FILES),
            ),
            set(),
            {_STEPS, _FAR},
            id="a-call-on-the-way-went",
        ),
        pytest.param(None, set(), set(_FILES), id="not-known"),
    ],
)
def test_the_tests_whose_way_to_an_oracle_can_have_moved(
    analyzer, moves, with_finding, judged
) -> None:
    assert _judged(analyzer, moves, with_finding).keys() == judged


def test_a_helper_file_that_is_no_test_any_more_moves_all_its_callers(analyzer) -> None:
    info = next(pf.file_info for pf in analyzer.parsed_files if pf.file_info.path == _HELPERS)
    info.is_test = False
    turned = frozenset({_HELPERS})
    tests = frozenset(_FILES) - turned

    found = _judged(analyzer, OracleMoves(tests=tests | turned, turned=turned))

    assert found.keys() == {_STEPS, _NEAR, _FAR, _BOTH, _SILENT}
    assert not found[_NEAR].cross_file_oracles


def test_a_test_keeps_its_rows_when_its_helper_could_not_be_read(analyzer, monkeypatch) -> None:
    walk = analyzer._walk_file

    def unread(pf, vocab):
        if pf.file_info.path == _HELPERS:
            return analyzer.walk_failed(pf, OSError("in use"))
        return walk(pf, vocab)

    monkeypatch.setattr(analyzer, "_walk_file", unread)
    assert _judged(analyzer, None).keys() == {"tests/__init__.py", _ALONE}


def test_without_a_graph_no_test_is_judged(analyzer) -> None:
    alone = HealthAnalyzer(None, {}, analyzer.parsed_files)
    assert _judged(alone, None) == {}
