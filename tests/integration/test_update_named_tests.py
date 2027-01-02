"""A coverage finding names the test file to extend that a fresh index names.

It can be the test of another function of the file, or one that only shares its name.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from .test_update_coverage import _report, _start
from .test_update_moved_bars import _long, _Repo, _shown

_FEES = "rules/fees.py"
_CODE = "def small(row):\n    return row\n\n\n" + _long("fees").replace("total", "found")
_SMALL = "from rules.fees import small\n\n\ndef test_small():\n    assert small(1) == 1\n"
_FEES_TEST = "from rules.fees import fees\n\n\ndef test_fees():\n    assert fees(*range(12))\n"
_PAIRED = "import rules.fees\n\n\ndef test_nothing():\n    assert True\n"


def _named(store: Path) -> dict[str, str]:
    """The markers that speak of the file, with their details."""
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return dict(
            db.execute(
                "SELECT biomarker_type, details_json FROM health_findings WHERE file_path = ? "
                "AND status = 'open' AND biomarker_type IN ('coverage_gap', 'untested_complexity')",
                (_FEES,),
            )
        )


def _says(repo: _Repo, test: str) -> None:
    named = _named(repo.path / ".repowise")
    assert named.keys() == {"coverage_gap", "untested_complexity"}
    assert all(f'"target_test": "{test}"' in details for details in named.values()), named


@pytest.mark.parametrize(
    "steps",
    [
        # Nobody tests the complex function itself: two files call the small one.
        [
            ({"tests/test_a.py": _SMALL, "tests/test_b.py": _SMALL}, "tests/test_a.py"),
            ({"tests/test_a.py": None}, "tests/test_b.py"),
            ({"tests/test_b.py": None, "tests/test_c.py": _SMALL}, "tests/test_c.py"),
        ],
        [
            ({"tests/test_z.py": _SMALL}, "tests/test_z.py"),
            ({"tests/test_z.py": None, "tests/test_a.py": _FEES_TEST}, "tests/test_a.py"),
        ],
        [
            ({"tests/a/test_fees.py": _PAIRED}, "tests/a/test_fees.py"),
            ({"tests/a/test_fees.py": None, "tests/b/test_fees.py": _PAIRED}, "tests/b/test_fees.py"),
        ],
    ],
    ids=["tests_of_a_small_function", "test_of_the_complex_function", "paired_by_name"],
)
def test_both_findings_name_the_test_of_now(tmp_path, monkeypatch, steps) -> None:
    (first, named), *later = steps
    repo = _start(tmp_path, monkeypatch, {_FEES: _CODE, **first, **_report(fees=range(0))})
    _says(repo, named)
    for files, named in later:
        different, _ = repo.follow(files)
        assert not different, _shown(different)
        _says(repo, named)
