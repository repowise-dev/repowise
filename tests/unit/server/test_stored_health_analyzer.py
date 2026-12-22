"""The Overview compares a week's health only when one scoring wrote both ends.

The headline's scoring is the version recorded with the health rows in
``state.json``, not the running server's: an upgraded server has not
rescored the rows yet.
"""

from __future__ import annotations

import json

from repowise.server.job_state import stored_health_analyzer


def test_reads_the_recorded_version(tmp_path) -> None:
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "state.json").write_text(json.dumps({"health_analyzer_version": 48}))
    assert stored_health_analyzer(tmp_path) == 48


def test_unrecorded_or_unreadable_is_unknown(tmp_path) -> None:
    assert stored_health_analyzer(tmp_path) is None
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "state.json").write_text("{not json")
    assert stored_health_analyzer(tmp_path) is None
    (tmp_path / ".repowise" / "state.json").write_text(json.dumps({"health_analyzer_version": "48"}))
    assert stored_health_analyzer(tmp_path) is None
